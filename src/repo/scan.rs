//! Port of NEE compat/python/optimize.py discover (f1b786ca, Apache-2.0).
use super::*;
use std::{
    fs,
    path::{Path, PathBuf},
};

const MAX_ENTRIES: usize = 4096;
const MAX_SOURCE: u64 = 256 * 1024;
const MAX_TOTAL: usize = 8 * 1024 * 1024;
const READERS: usize = 8;

// Files with a supported extension that never reach the index, by reason.
// Counts only. A skipped path or its contents must not appear in a response.
#[derive(Default, Serialize)]
pub(super) struct Skipped {
    pub name: usize,
    pub ignored: usize,
    pub linked: usize,
    pub oversized: usize,
    pub not_text: usize,
    pub sensitive: usize,
    /// Unopened folders. The files inside them are unknown and not counted above.
    pub folders: usize,
}

#[derive(Default)]
pub(super) struct Snapshot {
    pub sources: BTreeMap<String, Vec<u8>>,
    pub rules: Vec<(String, String)>,
    seen: BTreeSet<String>,
    directories: BTreeSet<String>,
    pub entries: usize,
    pub source_entries: usize,
    pub skipped: Skipped,
    pub bytes: usize,
    pub ignore: Sha256,
}

fn part_ok(part: &str) -> bool {
    !part.starts_with('.')
        && !part.ends_with([' ', '.'])
        && (1..=120).contains(&part.len())
        && part
            .chars()
            // Web frameworks name route folders [slug], (group) and $id.
            .all(|c| c.is_alphanumeric() || " ._-+@[]()$".contains(c))
        && !crate::device_name(part)
        && !review::sensitive(part)
        && !matches!(
            part.split('.')
                .next()
                .unwrap_or("")
                .to_ascii_lowercase()
                .as_str(),
            "env"
                | "key"
                | "keys"
                | "id_rsa"
                | "id_ed25519"
                | "id_ecdsa"
                | "id_dsa"
                | "private"
                | "keystore"
                | "auth"
        )
        && !matches!(
            part.to_ascii_lowercase().as_str(),
            "build"
                | "dist"
                | "node_modules"
                | "venv"
                | "__pycache__"
                | "vendor"
                | "site-packages"
                | "target"
                | "coverage"
                | "out"
                | "artifacts"
                | "cache"
                | "keys"
                | "id_rsa"
                | "id_ed25519"
        )
}

// Read the link itself. Following it could reach another volume or a network share.
#[cfg(windows)]
fn linked_folder(meta: &fs::Metadata) -> bool {
    use std::os::windows::fs::MetadataExt;
    meta.file_attributes() & 0x10 != 0
}
#[cfg(not(windows))]
fn linked_folder(_: &fs::Metadata) -> bool {
    false
}

fn supported(name: &str) -> bool {
    let name = name.to_ascii_lowercase();
    name.rsplit_once('.').is_some_and(|(base, ext)| {
        !base.ends_with(".min")
            && matches!(
                ext,
                "py" | "rs"
                    | "ts"
                    | "js"
                    | "jsx"
                    | "tsx"
                    | "go"
                    | "java"
                    | "cs"
                    | "c"
                    | "h"
                    | "cpp"
                    | "md"
                    | "toml"
                    | "html"
                    | "htm"
                    | "css"
                    | "scss"
                    | "liquid"
                    | "vue"
                    | "svelte"
                    | "php"
                    | "rb"
                    | "kt"
                    | "swift"
                    | "sh"
                    | "ps1"
                    | "sql"
            )
    })
}

// Conservative: '*' may also exclude across a separator. No exponential backtracking.
fn glob(pattern: &str, value: &str) -> bool {
    if !pattern.contains(['*', '?']) {
        return pattern == value;
    }
    let (mut p, mut v, mut star) = (pattern, value, None);
    while !v.is_empty() {
        if let Some(tail) = p.strip_prefix('*') {
            p = tail;
            star = Some((p, v));
        } else if let Some(c) = p.chars().next().filter(|c| *c == '?' || v.starts_with(*c)) {
            p = &p[c.len_utf8()..];
            v = &v[v.chars().next().unwrap().len_utf8()..];
        } else if let Some((tail, rest)) = star
            && let Some(c) = rest.chars().next()
        {
            v = &rest[c.len_utf8()..];
            p = tail;
            star = Some((p, v));
        } else {
            return false;
        }
    }
    p.trim_start_matches('*').is_empty()
}

impl Snapshot {
    fn controls(&mut self, dir: &Path, prefix: &str) -> Result<()> {
        for control in [
            ".gitignore",
            ".ignore",
            ".nisabaignore",
            ".git/info/exclude",
        ] {
            if control.starts_with(".git/") {
                let git = dir.join(".git");
                if !prefix.is_empty() || !files::exists(&git)? {
                    continue;
                }
                files::directory(&git)?;
                if !files::exists(&git.join("info"))? {
                    continue;
                }
                files::directory(&git.join("info"))?;
            }
            let path = dir.join(control);
            if !files::exists(&path)? {
                continue;
            }
            let raw = files::read(&path, 8192)?;
            self.ignore.update(prefix.as_bytes());
            self.ignore.update(control);
            self.ignore.update(Sha256::digest(&raw));
            let text = std::str::from_utf8(&raw).map_err(|_| Error::Denied)?;
            for line in text.trim_start_matches('\u{feff}').lines() {
                let rule = line.trim_end_matches(' ');
                // Never reopen an excluded subtree via a negation.
                if rule.is_empty() || rule.starts_with(['#', '!']) {
                    continue;
                }
                let pat = rule.trim_end_matches('/');
                require(
                    !pat.is_empty()
                        && pat.len() <= 256
                        && !pat.contains(['\\', '[', ']', '\0'])
                        && !pat
                            .trim_start_matches("**/")
                            .trim_end_matches("/**")
                            .contains("**"),
                    Error::Unsupported,
                )?;
                require(self.rules.len() < 256, Error::Limit)?;
                self.rules.push((prefix.to_owned(), pat.to_lowercase()));
            }
        }
        Ok(())
    }

    fn ignored(&self, name: &str) -> bool {
        let name = name.to_lowercase();
        self.rules.iter().any(|(base, rule)| {
            let Some(rel) = name.strip_prefix(base) else {
                return false;
            };
            let pattern = rule.trim_start_matches('/');
            let target = if rule.contains('/') {
                rel
            } else {
                rel.rsplit('/').next().unwrap()
            };
            glob(pattern, target) || pattern.strip_prefix("**/").is_some_and(|p| glob(p, target))
        })
    }

    pub(super) fn deleted_allowed(&self, name: &str) -> bool {
        if name.len() > 320 || !supported(name) || name.split('/').count() > 10 {
            return false;
        }
        let mut prefix = String::new();
        for part in name.split('/') {
            if !part_ok(part) {
                return false;
            }
            prefix.push_str(part);
            if self.ignored(&prefix)
                || (prefix != name && !self.directories.contains(&prefix.to_lowercase()))
            {
                return false;
            }
            prefix.push('/');
        }
        !self.seen.contains(&name.to_lowercase())
    }

    pub fn walk(&mut self, dir: &Path, prefix: &str, depth: usize, budget: &Budget) -> Result<()> {
        budget.check()?;
        require(depth <= 9, Error::Limit)?;
        files::directory(dir)?;
        // Hold this directory against replacement until traversal finishes.
        #[cfg(windows)]
        let _guard = {
            use std::os::windows::fs::OpenOptionsExt;
            let handle = fs::File::options()
                .read(true)
                .share_mode(3)
                .custom_flags(0x0220_0000)
                .open(dir)?;
            files::plain(&handle.metadata()?)?;
            handle
        };
        self.controls(dir, &prefix.to_lowercase())?;
        let mut children = Vec::new();
        for entry in fs::read_dir(dir)? {
            self.entries += 1;
            require(self.entries <= MAX_ENTRIES, Error::Limit)?;
            let entry = entry?;
            if let Ok(part) = entry.file_name().into_string() {
                // Count candidates before filtering without opening excluded paths.
                self.source_entries += usize::from(supported(&part));
                if part_ok(&part) {
                    children.push(part);
                } else if entry.file_type()?.is_dir() {
                    self.skipped.folders += 1;
                } else {
                    self.skipped.name += usize::from(supported(&part));
                }
            }
        }
        children.sort_unstable();
        let mut files = Vec::new();
        for part in children {
            budget.check()?;
            let name = format!("{prefix}{part}");
            let path = dir.join(&part);
            if name.len() > 320 || self.ignored(&name) {
                if path.symlink_metadata()?.is_dir() {
                    self.skipped.folders += 1;
                } else {
                    self.skipped.ignored += usize::from(supported(&part));
                }
                continue;
            }
            require(self.seen.insert(name.to_lowercase()), Error::Conflict)?;
            let meta = path.symlink_metadata()?;
            if files::plain(&meta).is_err() {
                if linked_folder(&meta) {
                    self.skipped.folders += 1;
                } else {
                    self.skipped.linked += usize::from(supported(&part));
                }
                continue;
            }
            if meta.is_dir() {
                if files::exists(&path.join(".git"))? {
                    self.skipped.folders += 1;
                    continue;
                }
                self.directories.insert(name.to_lowercase());
                self.walk(&path, &(name + "/"), depth + 1, budget)?;
            } else if meta.is_file() && supported(&part) {
                if meta.len() > MAX_SOURCE {
                    self.skipped.oversized += 1;
                    continue;
                }
                files.push((name, path));
            }
        }
        self.load(files, budget)
    }

    // Opening a cold file can be slow on Windows, so overlap the waits. The caller
    // still holds every ancestor directory. A batch bounds unaccounted memory.
    fn load(&mut self, files: Vec<(String, PathBuf)>, budget: &Budget) -> Result<()> {
        let mut files = files.into_iter().peekable();
        while files.peek().is_some() {
            let batch: Vec<_> = files.by_ref().take(READERS * 4).collect();
            let loaded = std::thread::scope(|scope| {
                let readers: Vec<_> = batch
                    .chunks(batch.len().div_ceil(READERS))
                    .map(|part| {
                        scope.spawn(move || {
                            part.iter()
                                .map(|(_, path)| {
                                    budget.check()?;
                                    files::read(path, MAX_SOURCE)
                                })
                                .collect::<Vec<_>>()
                        })
                    })
                    .collect();
                readers
                    .into_iter()
                    .map(|reader| reader.join().map_err(|_| Error::Storage))
                    .collect::<Result<Vec<_>>>()
            })?;
            for ((name, _), read) in batch.into_iter().zip(loaded.into_iter().flatten()) {
                let bytes = match read {
                    Ok(bytes) => bytes,
                    Err(Error::Denied) => {
                        self.skipped.linked += 1;
                        continue;
                    }
                    Err(Error::Limit) => {
                        self.skipped.oversized += 1;
                        continue;
                    }
                    Err(e) => return Err(e),
                };
                self.bytes += bytes.len();
                require(self.bytes <= MAX_TOTAL, Error::Limit)?;
                if !bytes
                    .iter()
                    .any(|b| *b < 32 && !matches!(b, b'\t' | b'\r' | b'\n'))
                    && std::str::from_utf8(&bytes).is_ok()
                {
                    require(self.sources.len() < MAX_FILES, Error::Limit)?;
                    self.sources.insert(name, bytes);
                } else {
                    self.skipped.not_text += 1;
                }
            }
        }
        Ok(())
    }
}
