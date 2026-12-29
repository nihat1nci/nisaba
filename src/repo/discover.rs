//! Local CLI only. Never attach source text to repo or MCP responses.
use super::*;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Query {
    query: String,
}

impl Core {
    pub(crate) fn discover(&self, input: &[u8], budget: &Budget) -> Result<Value> {
        require(
            input.len() <= self.config.execution.max_frame_bytes as usize,
            Error::Limit,
        )?;
        let Query { query } = serde_json::from_value(wire::decode(input)?)?;
        self.ranked_request(
            json!({"op":"scan", "query":query, "cache":"off"}),
            budget,
            true,
        )
    }
}

use proc_macro2::{Delimiter, TokenStream, TokenTree};

struct Item {
    owner: String,
    line: usize,
    first: usize,
    last: usize,
    function: bool,
    body: TokenStream,
}

fn ident(token: &TokenTree) -> Option<String> {
    let TokenTree::Ident(name) = token else {
        return None;
    };
    let value = name.to_string();
    Some(value.trim_start_matches("r#").to_owned())
}

// Token groups preserve physical line spans while ignoring comments and braces
// inside strings. Inspect modules and impls without expanding macros.
fn items(tokens: TokenStream, depth: usize, out: &mut Vec<Item>) {
    if depth > 32 {
        return;
    }
    let mut start = None;
    let mut kind = None;
    let mut name = None;
    let mut nested = false;
    let mut skip = false;
    for token in tokens {
        let first = *start.get_or_insert(token.span().start().line);
        let mut body = TokenStream::new();
        match &token {
            TokenTree::Group(g) if g.delimiter() == Delimiter::Bracket => {
                let attr = g.stream().to_string();
                skip |= matches!(attr.as_str(), "test" | "cfg (test)");
                continue;
            }
            TokenTree::Group(g) if g.delimiter() == Delimiter::Brace => {
                body = g.stream();
                if !skip && nested {
                    items(body.clone(), depth + 1, out);
                }
            }
            TokenTree::Punct(p) if p.as_char() == ';' => {}
            TokenTree::Ident(id) => {
                let key = id.to_string();
                if matches!(key.as_str(), "mod" | "impl" | "trait") && kind.is_none() {
                    nested = true;
                } else if !nested && name.is_none() {
                    if matches!(
                        key.as_str(),
                        "fn" | "struct" | "enum" | "const" | "static" | "type" | "union"
                    ) {
                        kind = Some(key);
                    } else if kind.is_some() && key != "mut" {
                        name = Some((
                            key.trim_start_matches("r#").to_owned(),
                            id.span().start().line,
                        ));
                    }
                }
                continue;
            }
            _ => continue,
        }
        if !skip
            && let Some((owner, line)) = name.take()
            && !review::sensitive(&owner)
        {
            out.push(Item {
                owner,
                line,
                first,
                last: token.span().end().line,
                function: kind.as_deref() == Some("fn"),
                body,
            });
        }
        start = None;
        name = None;
        kind = None;
        nested = false;
        skip = false;
    }
}

fn select(
    item: &Item,
    query: &BTreeSet<String>,
    anchors: &BTreeSet<String>,
    primary: bool,
) -> Option<(usize, usize, String, usize, &'static str)> {
    let key = item.owner.to_lowercase();
    let matched = rust_terms(&item.owner).intersection(query).count();
    let exact = query.contains(&key) && (key != "default" || query.len() == 1);
    let mut best = if exact && key.contains('_') {
        10
    } else if matched >= 2 {
        8
    } else if exact {
        5
    } else if matched > 0 {
        3
    } else {
        0
    };
    if !primary && !anchors.contains(&item.owner) {
        best = 0;
    }
    let mut site = (item.owner.clone(), item.line, "definition");
    let mut terms = BTreeSet::new();
    let mut stack = vec![item.body.clone()];
    while let Some(group) = stack.pop() {
        let mut tokens = group.into_iter().peekable();
        while let Some(token) = tokens.next() {
            let (name, call, literal) = match &token {
                TokenTree::Group(g) => {
                    stack.push(g.stream());
                    continue;
                }
                TokenTree::Literal(l) => {
                    let raw = l.to_string();
                    let Some(text) = raw.strip_prefix('"').and_then(|s| s.strip_suffix('"')) else {
                        continue;
                    };
                    if !item.function
                        || !text.contains('_')
                        || !query.contains(&text.to_lowercase())
                        || !text.starts_with(|c: char| c.is_alphabetic() || c == '_')
                        || !text.chars().all(|c| c.is_alphanumeric() || c == '_')
                    {
                        continue;
                    }
                    (text.to_owned(), false, true)
                }
                TokenTree::Ident(_) => (
                    ident(&token)?,
                    matches!(tokens.peek(),Some(TokenTree::Group(g)) if g.delimiter()==Delimiter::Parenthesis),
                    false,
                ),
                _ => continue,
            };
            let lower = name.to_lowercase();
            let exact = query.contains(&lower) && (lower != "default" || query.len() == 1);
            if exact {
                terms.insert(lower);
            }
            let anchor = anchors.contains(&name);
            let score = if call && anchor {
                9
            } else if !primary {
                0
            } else if literal {
                8
            } else if call && exact && name.contains('_') {
                7
            } else if anchor {
                4
            } else if call && exact {
                3
            } else if exact && name.contains('_') {
                2
            } else {
                0
            };
            if score > best && !review::sensitive(&name) {
                best = score;
                site = (
                    name,
                    token.span().start().line,
                    if call { "call" } else { "reference" },
                );
            }
        }
    }
    // Prefer an implementation with several distinct query hits to a helper
    // sharing only a word in its name.
    if primary && terms.len() >= 3 && best < 6 {
        best = 6;
        site = (item.owner.clone(), item.line, "definition");
    }
    (best > 0).then_some((best, terms.len(), site.0, site.1, site.2))
}

// Local Rust discovery resolves one hop from the selected bodies only.
// Ignore comments, strings, tests, dynamic dispatch and ambiguous declarations.
fn related_items(
    selected: &[Value],
    ranked: &[(&String, Signal, bool)],
    sources: &BTreeMap<String, Vec<u8>>,
    query: &BTreeSet<String>,
    budget: &Budget,
) -> Result<Vec<Value>> {
    const MAX_ITEMS: usize = 8;
    const MAX_LINES: usize = 180;

    let mut wanted = BTreeMap::<String, BTreeSet<usize>>::new();
    let mut qualified = BTreeMap::new();
    for (idx, site) in selected.iter().enumerate() {
        let path = site["path"].as_str().ok_or(Error::Invalid)?;
        let start = site["first"].as_u64().ok_or(Error::Invalid)? as usize;
        let end = site["last"].as_u64().ok_or(Error::Invalid)? as usize;
        let text = std::str::from_utf8(&sources[path]).map_err(|_| Error::Invalid)?;
        let code = text
            .lines()
            .skip(start - 1)
            .take(end - start + 1)
            .collect::<Vec<_>>()
            .join("\n");
        let Ok(tokens) = code.parse::<TokenStream>() else {
            continue;
        };
        let mut stack = vec![tokens];
        while let Some(stream) = stack.pop() {
            budget.check()?;
            let mut tokens = stream.into_iter().peekable();
            let mut prefix = Vec::new();
            while let Some(token) = tokens.next() {
                if let TokenTree::Group(g) = &token {
                    stack.push(g.stream());
                } else if let Some(name) = ident(&token)
                    && (name.starts_with(char::is_uppercase)
                        || matches!(tokens.peek(),Some(TokenTree::Group(g)) if g.delimiter()==Delimiter::Parenthesis))
                    && name.len() > 2
                    && name != "Self"
                    && name != "new"
                    && name != "default"
                    && !matches!(prefix.last(),Some(TokenTree::Punct(p)) if p.as_char()=='.')
                {
                    if let [.., module, TokenTree::Punct(a), TokenTree::Punct(b)] =
                        prefix.as_slice()
                        && a.as_char() == ':'
                        && b.as_char() == ':'
                        && let Some(owner) = ident(module)
                    {
                        qualified.insert((idx + 1, name.clone()), owner);
                    }
                    wanted.entry(name).or_default().insert(idx + 1);
                }
                prefix.push(token);
            }
        }
    }
    if wanted.is_empty() {
        return Ok(vec![]);
    }
    let mut defs = BTreeMap::new();
    for (path, signal, _) in ranked {
        budget.check()?;
        if signal.test || !path.ends_with(".rs") || !review::allowed_label(path) {
            continue;
        }
        let src = std::str::from_utf8(&sources[*path]).map_err(|_| Error::Invalid)?;
        if !src
            .split(|c: char| !c.is_alphanumeric() && c != '_')
            .any(|s| wanted.contains_key(s))
        {
            continue;
        }
        let Ok(stream) = src.parse::<TokenStream>() else {
            continue;
        };
        // Count complete lines, including comments and unusually long literals.
        let mut offsets = vec![0];
        offsets.extend(src.match_indices('\n').map(|(i, _)| i + 1));
        offsets.push(src.len());
        let mut list = vec![];
        items(stream, 0, &mut list);
        for item in list {
            if !wanted.contains_key(&item.owner) {
                continue;
            }
            defs.entry(item.owner).or_insert_with(Vec::new).push((
                path.as_str(),
                item.first,
                item.last,
                item.line,
                item.function,
                offsets[item.last] - offsets[item.first - 1],
            ));
        }
    }
    let mut rows = Vec::new();
    for (name, defs) in defs {
        let mut groups = BTreeMap::new();
        for &id in &wanted[&name] {
            let from = &selected[id - 1]["path"];
            let qualifier = qualified.get(&(id, name.clone()));
            let mut matches = defs.iter().filter(|(path, ..)| {
                if let Some(module) = qualifier {
                    let module_path = path.strip_suffix("/mod.rs").unwrap_or(path);
                    module_path
                        .rsplit('/')
                        .next()
                        .unwrap_or("")
                        .trim_end_matches(".rs")
                        == module
                } else {
                    from == path
                }
            });
            let entry = match (matches.next(), matches.next()) {
                (Some(d), None) => d,
                (None, None) if qualifier.is_none() && defs.len() == 1 && defs[0].4 => &defs[0],
                _ => continue,
            };
            groups.entry(*entry).or_insert_with(Vec::new).push(id);
        }
        for ((path, first, last, line, function, bytes), ids) in groups {
            if last - first >= 160
                || selected
                    .iter()
                    .any(|s| s["path"] == path && s["first"] == first)
            {
                continue;
            }
            let hits = rust_terms(&name).intersection(query).count();
            // A protocol string can sit in a dispatcher shared by many unrelated tools.
            // Each caller or matching query term earns one share of the line budget.
            let callers = ids
                .iter()
                .filter(|&&id| selected[id - 1]["kind"] != "reference")
                .count();
            let cost = (last - first + 1).max(bytes.div_ceil(100));
            if cost > MAX_LINES * (hits + callers) / MAX_ITEMS {
                continue;
            }
            let local = ids.iter().any(|id| selected[id - 1]["path"] == path);
            rows.push((
                Reverse(hits),
                Reverse(callers),
                Reverse(local),
                Reverse(function),
                cost,
                name.clone(),
                path,
                first,
                last,
                line,
                ids,
            ));
        }
    }
    rows.sort_unstable();
    let mut room = MAX_LINES;
    let mut result = Vec::new();
    for (_, _, _, _, cost, name, path, first, last, line, ids) in rows {
        if cost > room {
            continue;
        }
        room -= cost;
        result.push(
            json!({"path":path,"symbol":name,"line":line,"first":first,"last":last,
            "for_ids":ids}),
        );
        if result.len() == MAX_ITEMS {
            break;
        }
    }
    Ok(result)
}

// Withhold ambiguous results rather than choosing among near-ties by path.
pub(super) fn locations(
    ranked: &[(&String, Signal, bool)],
    sources: &BTreeMap<String, Vec<u8>>,
    limit: usize,
    query: &BTreeSet<String>,
    budget: &Budget,
) -> Result<(Vec<Value>, Vec<Value>)> {
    let candidates = ranked.iter().take(limit).filter(|(path, signal, _)| {
        path.ends_with(".rs")
            && !signal.test
            && signal.line.is_some()
            && signal.score >= 5
            && review::allowed_label(path)
    });
    let Some((_, best, _)) = candidates.clone().next() else {
        return Ok((vec![], vec![]));
    };
    if candidates
        .clone()
        .nth(3)
        .is_some_and(|(_, s, _)| s.score + 1 >= best.score)
    {
        return Ok((vec![], vec![]));
    }
    let primary: BTreeSet<_> = candidates
        .take(3)
        .take_while(|(_, s, _)| s.score * 2 >= best.score)
        .map(|(path, _, _)| path.as_str())
        .collect();
    let mut parsed = vec![];
    let mut anchors = BTreeSet::new();
    for (path, signal, _) in ranked.iter().take(limit) {
        budget.check()?;
        if !path.ends_with(".rs") || signal.test || !review::allowed_label(path) {
            continue;
        }
        let code = std::str::from_utf8(&sources[*path]).map_err(|_| Error::Invalid)?;
        let Ok(tokens) = code.parse::<TokenStream>() else {
            continue;
        };
        let mut owners = vec![];
        items(tokens, 0, &mut owners);
        for i in &owners {
            if i.function
                && (i.owner != "default" || query.len() == 1)
                && ((query.len() <= 8 || i.owner.contains('_'))
                    && query.contains(&i.owner.to_lowercase())
                    || rust_terms(&i.owner).intersection(query).count() >= 2)
            {
                anchors.insert(i.owner.clone());
            }
        }
        parsed.push((path.as_str(), owners));
    }
    let mut result = vec![];
    let mut files = 0;
    for (path, owners) in parsed {
        let mut matches = vec![];
        for i in &owners {
            budget.check()?;
            if let Some((score, hits, symbol, line, kind)) =
                select(i, query, &anchors, primary.contains(path))
            {
                matches.push((
                    Reverse(score),
                    Reverse(hits),
                    line,
                    json!({
                        "path":path,"symbol":symbol,"line":line,"kind":kind,
                        "first":i.first,"last":i.last,"owner":i.owner
                    }),
                ));
            }
        }
        // A literal protocol name belongs to its dispatchers, not unrelated
        // helpers that happen to mention words from a long request.
        if matches
            .iter()
            .any(|m| m.3["kind"] == "reference" && m.0.0 == 8)
        {
            matches.retain(|m| m.0.0 >= 8);
        }
        if !matches.is_empty() {
            matches.sort_by_key(|m| (m.0, m.1, m.2));
            result.extend(matches.into_iter().take(4).map(|m| m.3));
            files += 1;
            if files == 3 {
                break;
            }
        }
    }
    let related = related_items(&result, ranked, sources, query, budget)?;
    Ok((result, related))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn related_budget_rewards_direct_use_and_query_matches() {
        let src = format!(
            "fn submit() {{ audit(); total(); check(); shared(); huge(); }}\n\
             fn retry() {{ shared(); }}\n\
             fn audit() {{\n{0}}}\n\
             fn total() {{\n{0}}}\n\
             fn check() {{}}\n\
             fn shared() {{\n{0}}}\n\
             fn huge() {{ /* {1} */ }}",
            "    work();\n".repeat(30),
            "x".repeat(3000)
        );
        let path = String::from("orders.rs");
        let sources = BTreeMap::from([(path.clone(), src.into_bytes())]);
        let signal = Signal {
            score: 10,
            line: Some(1),
            test: false,
        };
        let selected = [
            json!({"path":path,"first":1,"last":1,"kind":"definition"}),
            json!({"path":path,"first":2,"last":2,"kind":"call"}),
        ];
        let rows = related_items(
            &selected,
            &[(&path, signal, false)],
            &sources,
            &rust_terms("submit total"),
            &Budget::new(Duration::from_secs(2)),
        )
        .unwrap();
        let names: Vec<_> = rows.iter().map(|r| r["symbol"].as_str().unwrap()).collect();
        assert_eq!(names, ["total", "shared", "check"]);
        assert_eq!(rows[1]["for_ids"], json!([1, 2]));
    }

    #[test]
    fn symbol_sites_use_real_groups() {
        let code = r##"pub fn lookup_entry(
    n: usize,
) -> usize { n }
impl View {
  fn render() {
     let text = r#"} lookup_entry()"#;
     // lookup_entry()
     obj.lookup_entry(1);
  }
}
fn indirect() { lib::lookup_entry(2); }
fn ignored() { let a = "lookup_entry()"; }"##;
        let mut list = vec![];
        items(code.parse().unwrap(), 0, &mut list);
        let q = rust_terms("lookup_entry");
        let a = BTreeSet::from(["lookup_entry".into()]);
        let hits: Vec<_> = list
            .iter()
            .filter_map(|i| select(i, &q, &a, true).map(|s| (s.4, s.3, i.first, i.last)))
            .collect();
        assert_eq!(
            hits,
            [
                ("definition", 1, 1, 3),
                ("call", 8, 5, 9),
                ("call", 11, 11, 11)
            ]
        );
    }
}
