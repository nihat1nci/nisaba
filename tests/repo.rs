//! NEE f1b786ca compat/python/test_optimizer.py, tests/test_graph.py and
//! files.rs hardening cases (Apache-2.0), adapted to the scoped Rust core.
use nisaba_core::{Core, Error, Result};
use serde_json::{Value, json};
use std::{
    fs,
    path::PathBuf,
    sync::atomic::{AtomicU32, Ordering},
};

struct Workspace(PathBuf);
impl Workspace {
    fn new() -> Self {
        static NEXT: AtomicU32 = AtomicU32::new(0);
        let root = std::env::temp_dir().join(format!(
            "nisaba-repo-{}-{}-İş",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        Self(root)
    }
    fn put(&self, name: &str, bytes: impl AsRef<[u8]>) {
        let p = self.0.join(name);
        fs::create_dir_all(p.parent().unwrap()).unwrap();
        fs::write(p, bytes).unwrap();
    }
    fn core(&self) -> Core {
        Core::open(&self.0).unwrap().with_repo(None).unwrap()
    }
}
impl Drop for Workspace {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}
fn ask(c: &Core, args: Value) -> Result<Value> {
    c.repository(&serde_json::to_vec(&args)?, &c.budget())
}
fn scan(c: &Core) -> Value {
    ask(c, json!({"op":"scan","query":"ledger"})).unwrap()
}
#[test]
fn opt_in_only_no_workspace_override_or_implicit_git() {
    let w = Workspace::new();
    let raw = Core::open(&w.0).unwrap();
    let q = json!({"op":"scan","query":"ledger"});
    assert_eq!(ask(&raw, q.clone()), Err(Error::Denied));
    let core = w.core();
    for field in ["root", "git_bin", "workspace", "paths", "command"] {
        let mut v = q.clone();
        v[field] = json!("../other");
        assert_eq!(ask(&core, v), Err(Error::Invalid));
    }
    assert_eq!(
        ask(&core, json!({"op":"clear","extra":true})),
        Err(Error::Invalid)
    );
    assert_eq!(
        ask(&core, json!({"op":"scan","query":"x","git":true})),
        Err(Error::Denied)
    );
    assert_eq!(
        core.repository(br#"{"op":"clear","op":"clear"}"#, &core.budget()),
        Err(Error::Invalid)
    );
    assert!(core.with_repo(Some(w.0.clone())).is_err());
}
#[test]
fn keys_same_length_edits_scope_refresh_revision_and_deletion() {
    let a = Workspace::new();
    let b = Workspace::new();
    for dir in [&a, &b] {
        dir.put("a.py", "def ledger(): pass");
        dir.put("b.py", "def other(): pass");
    }
    let (c, d) = (a.core(), b.core());
    let first = scan(&c);
    assert_eq!(first["cache"]["misses"], 2);
    assert_eq!(scan(&c)["cache"]["hits"], 2);
    assert_eq!(scan(&d), first);
    a.put("a.py", "def export(): pass");
    let edit = scan(&c);
    assert_eq!(edit["cache"]["hits"], 1);
    assert_ne!(edit["files"], first["files"]);
    assert_eq!(scan(&d)["files"], first["files"]);
    for opts in [
        json!({"revision":"v2"}),
        json!({"limit":1}),
        json!({"cache":"refresh"}),
        json!({"cache":"off"}),
        json!({"query":"export"}),
    ] {
        let mut request = json!({"op":"scan","query":"ledger"});
        request
            .as_object_mut()
            .unwrap()
            .extend(opts.as_object().unwrap().clone());
        assert_eq!(ask(&c, request).unwrap()["cache"]["hits"], 0);
    }
    scan(&c);
    a.put(".gitignore", "b.py\n");
    assert_eq!(scan(&c)["cache"]["hits"], 0);
    assert_eq!(scan(&c)["indexed"], 1);
    fs::remove_file(a.0.join("a.py")).unwrap();
    assert_eq!(scan(&c)["indexed"], 0);
    a.put("a.py", "def export(): pass");
    assert_eq!(scan(&c)["cache"]["hits"], 0);
    assert_eq!(ask(&c, json!({"op":"clear"})).unwrap()["cleared"], true);
    assert_eq!(scan(&c)["cache"]["hits"], 0);
    assert_eq!(scan(&d)["cache"]["hits"], 2);
}
#[test]
fn coverage_warning_tracks_exclusions_even_on_cache_hits() {
    let w = Workspace::new();
    w.put("ledger.py", "def ledger(): pass");
    w.put("other.py", "pass");
    let c = w.core();
    let request = json!({"op":"scan", "query":"ledger", "limit":1});
    let run = || ask(&c, request.clone()).unwrap();
    let first = run();
    assert_eq!(first["indexed"], 2);
    assert!(first["coverage_warning"].is_null());

    w.put("auth.py", "def hidden_marker(): pass");
    let filtered = run();
    assert_eq!(filtered["cache"]["hits"], 2);
    assert_eq!(filtered["indexed"], 2);
    assert_eq!(filtered["files"], first["files"]);
    assert!(filtered["coverage_warning"].is_string());
    assert!(!filtered.to_string().contains("auth.py"));
    assert!(!filtered.to_string().contains("hidden_marker"));
    fs::remove_file(w.0.join("auth.py")).unwrap();
    assert!(run()["coverage_warning"].is_null());

    w.put("other.py", "api_key = 'private_marker'");
    let redacted = run();
    assert_eq!(redacted["indexed"], 1);
    assert_eq!(redacted["coverage_warning"], filtered["coverage_warning"]);
    assert!(!redacted.to_string().contains("other.py"));
    assert!(!redacted.to_string().contains("private_marker"));
}
#[test]
fn skipped_files_are_counted_by_reason_without_paths() {
    let w = Workspace::new();
    w.put("ledger.py", "def ledger(): pass");
    w.put("site.ts", "export const home = 'https://example.test/';");
    w.put("auth.py", "pass");
    w.put(".gitignore", "local.py\n");
    w.put("local.py", "pass");
    w.put("long.rs", vec![b'x'; 262145]);
    w.put("raw.rs", b"\x7fELF\0");
    w.put("config.js", "const api_key = 'private_marker';");
    w.put("one.go", "package one");
    fs::hard_link(w.0.join("one.go"), w.0.join("two.go")).unwrap();
    w.put("photo.png", "not a source file");
    // One dependency folder, one ignored folder and one nested repository.
    w.put("node_modules/lib.js", "x");
    w.put("tmp/local.py/a.py", "x");
    w.put("sub/.git/HEAD", "x");
    let c = w.core();
    for _ in 0..2 {
        let r = scan(&c);
        assert_eq!(r["indexed"], 2, "{r}");
        assert_eq!(
            r["skipped"],
            json!({"name":1,"ignored":1,"linked":2,"oversized":1,"not_text":1,"sensitive":1,"folders":3})
        );
        assert!(r["coverage_warning"].is_string());
        for hidden in [
            "auth",
            "local",
            "long",
            "raw",
            "config",
            "private_marker",
            "photo",
        ] {
            assert!(!r.to_string().contains(hidden), "{hidden}: {r}");
        }
    }
}
#[test]
fn related_files_define_what_the_matches_call() {
    let w = Workspace::new();
    w.put("src/links.py", "def open_link(clock, rules, index):\n    index.get(1)\n    helper()\n    return clock.now() < rules.add_months(3)\n\ndef helper(): pass");
    w.put("src/clock.py", "def now():\n    return 0");
    w.put("src/timer.py", "def now():\n    return 1");
    w.put(
        "src/month_rules.py",
        "\"\"\"Months.\"\"\"\ndef add_months(n): pass",
    );
    // Short, ambiguous, local, test-only and withheld definitions are not evidence.
    w.put("src/store.py", "def get(key): pass");
    w.put("src/unused.py", "def helper(): pass");
    w.put("tests/test_rules.py", "def add_months(n): pass");
    let c = w.core();
    let request = json!({"op":"scan","query":"open link"});
    let first = ask(&c, request.clone()).unwrap();
    assert_eq!(
        first["related"],
        json!([
            {"path":"src/clock.py","symbol":"now","line":1,"from":"src/links.py"},
            {"path":"src/month_rules.py","symbol":"add_months","line":2,"from":"src/links.py"}
        ])
    );
    assert_eq!(
        ask(&c, request.clone()).unwrap()["related"],
        first["related"]
    );
    w.put("src/clock.py", "def now():\n    api_key = 'private_marker'");
    let withheld = ask(&c, request).unwrap();
    assert_eq!(withheld["related"].as_array().unwrap().len(), 1);
    assert!(!withheld.to_string().contains("clock.py"));
    // No match means no neighbours either.
    assert_eq!(
        ask(&c, json!({"op":"scan","query":"xylophone"})).unwrap()["related"],
        json!([])
    );
}
#[test]
fn plural_and_camel_case_names_match_the_query() {
    let w = Workspace::new();
    w.put("src/webhooks.js", "function retryDelay(attempt) {}");
    w.put("src/address.py", "def class_name(): pass");
    w.put("src/other.ts", "export function readFile() {}");
    let c = w.core();
    let top = |query: &str| {
        let r = ask(&c, json!({"op":"scan","query":query,"limit":1})).unwrap();
        (
            r["files"][0]["path"].as_str().unwrap().to_owned(),
            r["files"][0]["context"]["score"].as_u64().unwrap(),
        )
    };
    assert_eq!(top("webhook retry"), ("src/webhooks.js".into(), 3));
    assert_eq!(top("retryDelay").0, "src/webhooks.js");
    assert_eq!(top("addresses").1, 0);
    assert_eq!(top("address"), ("src/address.py".into(), 1));
    assert_eq!(top("readfile").0, "src/other.ts");
}
#[test]
fn framework_route_folders_are_indexed() {
    let w = Workspace::new();
    for path in [
        "app/[slug]/page.tsx",
        "app/(shop)/cart.tsx",
        "routes/order.$id.tsx",
        "src/+page.svelte",
    ] {
        w.put(path, "export function ledger() {}");
    }
    let r = scan(&w.core());
    assert_eq!(r["indexed"], 4, "{r}");
    assert_eq!(r["skipped"]["folders"], 0);
    assert!(r["coverage_warning"].is_null());
}
#[test]
fn web_sources_rank_by_the_names_they_introduce() {
    let w = Workspace::new();
    w.put(
        "sections/main.liquid",
        "<div class=\"page\">\n  {%- render 'price-badge', product: product -%}\n</div>",
    );
    w.put(
        "snippets/price-badge.liquid",
        "<span id=\"PriceBadge\">{{ price }}</span>",
    );
    w.put(
        "assets/base.css",
        "body { margin: 0 }\n.price-badge { color: red }",
    );
    w.put("assets/vars.scss", "--badge-color: red;");
    w.put("index.html", "<main id='badge'></main>");
    w.put("lib/cart.php", "<?php\nfunction price_total() {}");
    w.put("lib/UNRELATED.RB", "def close; end");
    let c = w.core();
    let r = ask(&c, json!({"op":"scan","query":"price badge"})).unwrap();
    assert_eq!(r["indexed"], 7, "{r}");
    let file = |path: &str| {
        r["files"]
            .as_array()
            .unwrap()
            .iter()
            .find(|f| f["path"] == path)
            .unwrap()["context"]
            .clone()
    };
    assert_eq!(r["files"][0]["path"], "snippets/price-badge.liquid");
    assert_eq!(file("sections/main.liquid")["line"], 2);
    assert_eq!(file("assets/base.css")["line"], 2);
    assert_eq!(file("assets/vars.scss")["line"], 1);
    assert_eq!(file("index.html")["line"], 1);
    assert_eq!(file("lib/cart.php")["line"], 2);
    assert_eq!(file("lib/UNRELATED.RB")["score"], 0);
}
#[test]
fn candidate_file_limit_is_exact() {
    let w = Workspace::new();
    for i in 0..1024 {
        w.put(&format!("{i}.css"), "a{}");
    }
    // Creating the files is slow on some disks. Only the scan itself is timed.
    let c = w.core();
    let r = scan(&c);
    assert_eq!(r["indexed"], 1024);
    assert_eq!(scan(&c)["cache"]["hits"], 1024);
    // A file that is not indexed does not use up the limit.
    w.put("raw.css", b"\0");
    assert_eq!(scan(&c)["skipped"]["not_text"], 1);
    w.put("one-more.css", "a{}");
    assert_eq!(
        ask(&c, json!({"op":"scan","query":"ledger"})),
        Err(Error::Limit)
    );
}
#[test]
fn rust_definitions_outrank_imports_and_repeated_uses() {
    let w = Workspace::new();
    w.put(
        "src/ledger.rs",
        "use std::io;\npub(crate) async fn load_ledger() {}",
    );
    w.put("src/api.rs", "use crate::ledger::load_ledger;");
    w.put("src/bridge.rs", "mod ledger;");
    w.put(
        "src/view.rs",
        "fn show() {\n    ledger::read();\n".repeat(8),
    );
    w.put("src/model.rs", "pub struct LedgerEntry;");
    w.put("src/unrelated.rs", "// load_ledger\npub fn new() {}");
    let c = w.core();
    let request = json!({"op":"scan", "query":"load_ledger in Rust"});
    let first = ask(&c, request.clone()).unwrap();
    let files = first["files"].as_array().unwrap();
    assert_eq!(files[0]["path"], "src/ledger.rs");
    assert_eq!(files[0]["context"]["line"], 2);
    assert_eq!(files[1]["path"], "src/api.rs");
    let score = |path: &str| {
        files.iter().find(|f| f["path"] == path).unwrap()["context"]["score"]
            .as_u64()
            .unwrap()
    };
    assert!(score("src/ledger.rs") > score("src/api.rs"));
    assert!(score("src/model.rs") > score("src/view.rs"));
    assert_eq!(score("src/bridge.rs"), score("src/view.rs"));
    assert_eq!(score("src/unrelated.rs"), 0);
    assert!(first.get("excerpts").is_none() && first.get("locations").is_none());
    assert!(!first.to_string().contains("use std::io"));
    let warm = ask(&c, request).unwrap();
    assert_eq!(warm["files"], first["files"]);
    assert_eq!(warm["cache"]["hits"], 6);
}

#[test]
fn nested_ignores_links_binary_secrets_and_unicode() {
    let w = Workspace::new();
    w.put(
        ".gitignore",
        "**/extra.py\noutbox/\n/root.py\n*.tmp.py\n!extra.py\n",
    );
    w.put("src/.gitignore", "priv?te.py\n");
    w.put("src/.nisabaignore", "experimental/\n");
    w.put("src/.ignore", "legacy.py\n");
    for p in [
        "src/private.py",
        "src/extra.py",
        "extra.py",
        "src/legacy.py",
        "src/experimental/b.py",
        "outbox/a.py",
        "file.tmp.py",
        "node_modules/lib.py",
        "target/app.rs",
        "dist/b.py",
        "root.py",
        "secrets.py",
        ".env.py",
        "api-key.rs",
        "a.exe",
    ] {
        w.put(p, "raise Exception()");
    }
    w.put("raw.rs", b"\x7fELF\0");
    w.put("malformed.py", [255, 255]);
    w.put("key.py", "def helper():pass");
    w.put("sensitive.py", "api_key = 'private_marker'");
    w.put("long.rs", vec![b'x'; 262145]);
    w.put("src/Ödeme 日本.py", "def ödeme(): pass");
    w.put("src/root.py", "def ledger(): pass");
    w.put("link.py", "def ledger(): pass");
    fs::hard_link(w.0.join("link.py"), w.0.join("linked.py")).unwrap();
    let c = w.core();
    let r = scan(&c);
    assert_eq!(r["indexed"], 2, "{r}");
    assert_eq!(r["files"][0]["path"], "src/root.py");
    assert_eq!(r["files"][1]["path"], "src/Ödeme 日本.py");
    assert!(!r.to_string().contains("private_marker"));
    w.put("src/.gitignore", "[a-z].py\n");
    assert_eq!(
        ask(&c, json!({"op":"scan","query":"x"})),
        Err(Error::Unsupported)
    );
}
#[test]
fn cancellation_failure_and_recovery_preserve_previous_generation() {
    let w = Workspace::new();
    w.put("x.rs", "pub fn ledger() {}");
    let c = w.core();
    assert_eq!(scan(&c)["files"][0]["context"]["line"], 1);
    let b = c.budget();
    b.cancel();
    assert_eq!(c.repository(b"{}", &b), Err(Error::Cancelled));
    w.put(".ignore", vec![b' '; 8193]);
    assert_eq!(
        ask(&c, json!({"op":"scan","query":"ledger"})),
        Err(Error::Limit)
    );
    fs::remove_file(w.0.join(".ignore")).unwrap();
    assert_eq!(scan(&c)["cache"]["hits"], 1);
    w.put("nisaba.toml", "[execution]\nmax_files=1");
    assert_eq!(
        ask(&c, json!({"op":"scan","query":"ledger"})),
        Err(Error::Conflict)
    );
    assert_eq!(
        ask(&w.core(), json!({"op":"scan","query":"x","limit":2})),
        Err(Error::Invalid)
    );
}
#[test]
fn relevance_beats_incidental_mentions_and_ties_are_stable() {
    let w = Workspace::new();
    w.put("z.py", "def ledger(): pass");
    w.put("tests/test_z.py", "def test_ledger(): pass");
    w.put("a.py", "ledger()");
    w.put("tests/zz.rs", "fn ledger() {}");
    w.put("b.ts", "export function irrelevant() {}");
    let c = w.core();
    let r = scan(&c);
    assert_eq!(r["files"][0]["path"], "z.py");
    assert_eq!(r["files"][1]["path"], "tests/test_z.py");
    assert_eq!(r["files"][2]["path"], "tests/zz.rs");
    assert_eq!(r["files"][3]["path"], "a.py");
    assert_eq!(r["files"], scan(&c)["files"]);
}
#[cfg(unix)]
#[test]
fn symlink_directory_and_file_are_excluded() {
    use std::os::unix::fs::symlink;
    let w = Workspace::new();
    let other = Workspace::new();
    other.put("outside.py", "def ledger(): pass");
    symlink(&other.0, w.0.join("other")).unwrap();
    symlink(other.0.join("outside.py"), w.0.join("inside.py")).unwrap();
    assert_eq!(scan(&w.core())["indexed"], 0);
}

#[test]
fn depth_and_source_limits_fail_without_partial_results() {
    let w = Workspace::new();
    let c = w.core();
    w.put("a/b/c/d/e/f/g/h/i/j/k.py", "pass");
    assert_eq!(
        ask(&c, json!({"op":"scan","query":"ledger"})),
        Err(Error::Limit)
    );
    let w = Workspace::new();
    let c = w.core();
    for i in 0..33 {
        w.put(&format!("{i}.rs"), vec![b'x'; 262144]);
    }
    assert_eq!(
        ask(&c, json!({"op":"scan","query":"ledger"})),
        Err(Error::Limit)
    );
}

#[cfg(windows)]
#[test]
fn junction_swap_cannot_reuse_previous_evidence() {
    let w = Workspace::new();
    let outside = Workspace::new();
    w.put("src/a.py", "def ledger():pass");
    let core = w.core();
    assert_eq!(scan(&core)["indexed"], 1);
    outside.put("a.py", "def ledger():pass");
    let link = w.0.join("src");
    fs::rename(&link, w.0.join(".old")).unwrap();
    let ps = PathBuf::from(std::env::var_os("SystemRoot").unwrap())
        .join(r"System32\WindowsPowerShell\v1.0\powershell.exe");
    assert!(std::process::Command::new(ps)
        .args(["-NoProfile","-NonInteractive","-Command","$ErrorActionPreference='Stop'; New-Item -ItemType Junction -Path $env:NISABA_TEST_LINK -Target $env:NISABA_TEST_TARGET | Out-Null"])
        .env("NISABA_TEST_LINK",&link).env("NISABA_TEST_TARGET",&outside.0)
        .status().unwrap().success());
    let r = scan(&core);
    fs::remove_dir(&link).unwrap();
    assert_eq!(r["indexed"], 0);
    assert_eq!(r["cache"]["hits"], 0);
    // The junction and the hidden original.
    assert_eq!(r["skipped"]["folders"], 2);
}
