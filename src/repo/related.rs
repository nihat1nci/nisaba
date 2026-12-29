//! Files that define what a match calls. A review often needs the unit or boundary rule
//! that lives there. Names only: nothing is imported, resolved or executed.
use super::*;

const MAX_FROM: usize = 4;
const MAX_RELATED: usize = 3;

type Place<'a> = (&'a str, usize);

/// Called names with the receiver in front of a dot, such as `clock.now(` or `add_months(`.
fn calls(code: &str) -> BTreeSet<(&str, &str)> {
    let ident = |c: char| c.is_alphanumeric() || c == '_';
    let tail = |text: &str| text.trim_end_matches(ident).len();
    code.lines()
        .flat_map(|row| row.match_indices('(').map(move |(at, _)| &row[..at]))
        .filter_map(|before| {
            let start = tail(before);
            let name = &before[start..];
            let receiver = before[..start]
                .strip_suffix('.')
                .map_or("", |owner| &owner[tail(owner)..]);
            name.starts_with(|c: char| c.is_alphabetic() || c == '_')
                .then_some((receiver, name))
        })
        .collect()
}

pub(super) fn files(
    ranked: &[(&String, Signal, bool)],
    sources: &BTreeMap<String, Vec<u8>>,
    limit: usize,
    budget: &Budget,
) -> Result<Vec<Value>> {
    let text = |path: &String| std::str::from_utf8(&sources[path]).map_err(|_| Error::Invalid);
    let mut declared: BTreeMap<&str, Vec<Place>> = BTreeMap::new();
    // Only indexed files. Withheld ones must not surface through a neighbour.
    for (path, ..) in ranked.iter().filter(|(_, signal, _)| !signal.test) {
        budget.check()?;
        for (n, row) in text(path)?.lines().enumerate() {
            if let Some(name) = declaration(row) {
                declared.entry(name).or_default().push((path, n + 1));
            }
        }
    }
    // Consumers can use a narrower threshold than the scan. Deduplicate only
    // against the files the consumer actually selects.
    let mut found: BTreeMap<&str, (bool, &str, usize, &str)> = BTreeMap::new();
    // Same cut as discovery. The neighbours of a weak match are noise.
    let best = ranked.first().map_or(0, |(_, signal, _)| signal.score);
    for (from, ..) in ranked
        .iter()
        .take(limit.min(MAX_FROM))
        .filter(|(_, signal, _)| signal.score > 0 && signal.score * 2 >= best)
    {
        budget.check()?;
        for (receiver, name) in calls(text(from)?) {
            let Some(places) = declared.get(name) else {
                continue;
            };
            if places.iter().any(|(path, _)| path == from) || review::sensitive(name) {
                continue;
            }
            let owner = words(receiver);
            let named: Vec<&Place> = places
                .iter()
                .filter(|(path, _)| {
                    let file = path.rsplit('/').next().unwrap_or(path);
                    !owner.is_disjoint(&words(file.split('.').next().unwrap_or(file)))
                })
                .collect();
            // A shared name such as `get` needs a receiver that points to one file.
            let (strong, &(path, line)) = match (&named[..], &places[..]) {
                ([place], _) => (true, *place),
                ([], [place]) if name.len() > 3 => (false, place),
                _ => continue,
            };
            {
                let next = (strong, name, line, from.as_str());
                let kept = found.entry(path).or_insert(next);
                if strong && !kept.0 {
                    *kept = next;
                }
            }
        }
    }
    let mut rows: Vec<_> = found.into_iter().collect();
    rows.sort_by_key(|(path, (strong, ..))| (Reverse(*strong), *path));
    Ok(rows
        .into_iter()
        .take(MAX_RELATED)
        .map(|(path, (_, symbol, line, from))| {
            json!({"path":path, "symbol":symbol, "line":line, "from":from})
        })
        .collect())
}
