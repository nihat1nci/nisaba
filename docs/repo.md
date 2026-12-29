# Workspace scans

Run Nisaba in a trusted local workspace. Start one connection for a session. Scanning is off on a default MCP connection. The host grants access at launch. Requests cannot select a directory, executable or arbitrary path.

```powershell
$base = "$env:LOCALAPPDATA\Programs\Nisaba\v2.0.0-rc.2"
$entry = @('-I','-S','-B','-X','utf8',"$base\nisaba.py")
'{"op":"scan","query":"refund ledger policy","limit":5}' | & "$base\nisaba-hermes\python.exe" @entry repo
& "$base\nisaba-hermes\python.exe" @entry mcp --stdio --repo --context
```

Call `nisaba_repo` with the same JSON. The ranked list includes relative paths, a lexical score, the best matching line and a test hint. Use the host to inspect selected lines. Pass reviewed excerpts to [context selection](context.md) if needed. Treat paths and all project data as untrusted. A missing signal or omitted file does not prove that a dependency is absent.

Check `coverage_warning` before drawing conclusions. A message means the scanner encountered names with supported source extensions that it did not index. For example, the name filter skips `auth.py`. The warning discloses no excluded paths or contents and is recalculated even on cache hits. A `null` value cannot establish full coverage because the scanner never enters excluded directories. The result `limit` only shortens the ranked list and does not trigger this warning.

The source build reports `skipped` counts without exposing excluded paths. File counters cover unsupported or sensitive names (`name`), ignore rules (`ignored`), links (`linked`), files larger than 256 KiB (`oversized`), binary or invalid UTF-8 input (`not_text`) and sensitive contents (`sensitive`). The separate `folders` count includes unopened directories such as nested repositories, hidden directories and build outputs. The scanner cannot count files inside these folders.

For ordinary repository scans, `related` lists up to three files that may define functions called by the strongest matches. Each entry gives the caller in `from` and the suggested definition's `path`, `symbol` and `line`. A receiver such as `clock` in `clock.now()` can disambiguate the file. These are lexical hints. A file may occur in both `files` and `related`. Apply your score and file limits first, retain dependencies of selected callers, then deduplicate against the paths you actually chose.

## Automatic Rust discovery for pathless reviews

Use a trusted source build from a host that has permission to inspect the workspace. The local CLI accepts `{"query":"review close_ledger"}` on stdin with `nisaba discover --workspace <root>`. It scans with caching off and checks both for likely credentials and for sensitive source content. The CLI returns metadata for up to 12 sites in `locations`. It sends no source text.

A `definition` identifies a declaration, a `call` identifies an invocation, and a `reference` records another use. The following example places a call to `close_ledger` on line 42 inside `settle`.

```json
{"path":"src/ledger.rs","symbol":"close_ledger","kind":"call","line":42,"owner":"settle","first":38,"last":51}
```

The `path` is relative to the workspace. The `first` and `last` lines bound the enclosing function or item named by `owner`. All line numbers are one-based and both endpoints are inclusive. These matches are lexical. Check the source to resolve aliases or distinguish methods with the same name.

On a strong match, `discover` returns a more precise `related` list for the selected Rust items. It looks for calls and type names with a unique indexed definition. Each entry contains `path`, `symbol`, `line`, `first`, `last` and `for_ids`. These IDs index `locations` starting at one. The reader can include up to eight direct definitions, each at most 160 lines, with a combined limit of 180 extra lines. The cost of each definition is the greater of its line count and its UTF-8 byte count divided by 100, rounded up. Each matching query term or selected caller earns one eighth of the 180-unit budget. A string reference alone adds no caller credit. Ties favor smaller definitions. Ambiguous definitions and items already selected are skipped.

The ranker matches Rust declarations, paths, compound identifiers, module names and qualified uses. Repeated mentions do not accumulate points. The host adapter uses the first 512 UTF-8 bytes of the trimmed objective, ending at a character boundary. It keeps the original task for the model.

- Eligible candidates need a Rust source path outside the test classification, a matching line and a score of at least 5. If the fourth eligible candidate is within one point of the best, the shortlist is ambiguous.
- Discovery uses up to three eligible candidates with at least half the best score as anchors. Each can yield several sites. Weak, missing or ambiguous matches yield an empty list.

The [Codex adapter](../integrations/codex/nisaba_client.py) defaults to a local Maestro plan without a scan or measurement bucket (`reason="default"`). Use `prepare_discovery(..., strategy="auto")` to compare readers. Keep `audit["route"]` on the host.

The estimate counts distinct file and line pairs across definitions, calls, references and direct dependencies. A full overview requires a uniquely defined symbol and either at most 160 lines or a call to a uniquely defined symbol from a different owner. The same eligibility and budget checks apply with and without measurements.

#### Cold start

The CLI preview `--discover` and automatic reviews with `costs=None` use these estimates. The host can set `history_tokens` to a positive integer estimating the history replayed per round (default 22,000). The baseline assumes 22,000 fresh input tokens, 7,000 output tokens and six history replays. An eligible overview gets credit for one avoided round (`saved = 1`, otherwise zero). Its source is charged for three extra rounds.

```text
packet_tokens  = 12 * lines + 32 * (location_count + related_count)
maestro_tokens = 22000 + 7000 + 6 * history_tokens
full_tokens    = maestro_tokens - saved * history_tokens + 3 * packet_tokens
```

#### Measured costs

When the host passes a [`DiscoveryCosts` profile](../integrations/codex/README.md#optional-measured-reader-selection) to automatic selection, each mode’s estimate is the rounded mean of total input plus output. This includes failed reviews, replayed history and cached input counted once. The comparison estimates token volume. It does not price cache discounts or select a model.

The route’s `bucket` combines the match type (`weak` without a unique definition, `linked` with a qualifying call, otherwise `direct`) and size (`0` through 160 lines, `1` through 320, `2` through 480, `3` above 480). For example, `linked:1` covers 161–320 lines. The audit includes run and pass counts for each mode in this bucket. An empty profile starts with no observations and stays on Maestro until both modes have enough verified trials.

| First matching condition | `mode` | `reason` |
|---|---|---|
| No definition | `maestro` | `weak` |
| More than 480 lines or `packet_tokens > window_tokens - output_tokens` | `maestro` | `budget` |
| Ineligible for a full overview | `maestro` | `cost` |
| Profile supplied and either mode has fewer than three runs in this bucket | `maestro` | `insufficient` |
| With a profile, the full reader has no passes or a lower pass rate than Maestro | `maestro` | `quality` |
| `full_tokens < maestro_tokens` | `full` | `saving` |
| Equal or higher estimate | `maestro` | `cost` |

The [Codex host](../integrations/codex/README.md#local-rust-discovery) receives a plan in both modes. Only `full` adds locations. The local packet contains no source. Its UTF-8 byte length must fit both the plan’s `context_bytes` and the remaining window (32,768 minus 4,096 by default). Check any coverage warning separately. A location grants no read permission.

### Rust field matching

In Maestro mode, the [Codex host](../integrations/codex/README.md#local-rust-discovery) can pass `**WorkspaceSearch.field_options(audit)` to the reader. Only `reason="weak"` supplies the discovery query and `field_paths` from `audit["scan"]["files"]`. Type matching considers only `.rs` paths shared by that list, the approved snapshot and any requested `paths`. The host still controls access to the entire search tree.

On the first overview, a `pub struct` qualifies when words in the query match at least three public field names and at least half of its public fields, ignoring case. The reader prioritizes more matches and can include directly referenced public structs and enums. It skips ambiguous type names and accepts only simple declarations spanning at most 32 lines without nested braces, plus up to three preceding attribute lines. Returned blocks share a limit of six types, 96 lines and 4,096 UTF-8 bytes of source.

## Optional Git comparison

Explicitly grant a trusted absolute Git executable outside the workspace. Use a regular checkout with a commit at HEAD. Example for Git for Windows installed in Program Files.

```powershell
$git = "$env:ProgramFiles\Git\cmd\git.exe"
'{"op":"scan","query":"refund","git":true}' | & "$base\nisaba-hermes\python.exe" @entry repo --repo-git $git
& "$base\nisaba-hermes\python.exe" @entry mcp --stdio --repo --repo-git $git
```

The Git view compares regular text blobs in HEAD, the index and the workspace. It reports staged and working changes separately, plus untracked files. Each range covers the differing middle after removing a common prefix and suffix. Line numbering starts at one. CRLF and LF compare equally. A range may contain unchanged lines between edits. Renames appear as additions and deletions. File modes, external filters, submodules and unmerged indexes are outside this comparison. Skipped files and removed parent directories may hide deletions. `git.changed` counts visible changes. The first `limit` paths are returned in lexical order. The separate relevance list uses score first, then change state, test hint and path.

Only Git plumbing for index records, HEAD and blob reads is invoked. No checkout, stage, write, shell, hooks, text conversion, external diff or fetch. Use a trusted, stable local Git installation and metadata. Linked worktrees, alternate object stores, includes and metadata links are refused. The reader bounds each Git response to 8 MiB, metadata to 16,384 entries, each tree to 4,096 records and the comparison to 1,024 eligible paths. Concurrent edits can span more than one filesystem snapshot. Retry after writers finish.

## Scope and limits

- One synchronous scan per core. No daemon. The default deadline is 2 seconds. File type checks and path checks cover local Unicode names and exclude links, Windows reparse points, nested repositories, hidden files, dependency and output folders. The scanner rejects ambiguous names but accepts framework route names such as `[slug]`, `(group)` and `$id`. Keep unrelated writers away while scanning.
- Maximum depth 9 below the workspace, 4,096 entries, 1,024 candidate files, 256 KiB each and 8 MiB input. At most 12 ranked paths, subject to the workspace limits. Exceeding a scan budget fails the request. Exclude large folders in `.nisabaignore` to stay within it. Up to eight threads read the files of one folder while its handle is held. Oversized individual files, non-UTF-8 data and control characters are skipped.
- Extension matching ignores case. Supported sources include Python, Rust, JavaScript, TypeScript, JSX, TSX, Go, Java, C#, C, C++, Markdown, TOML, HTML, CSS, SCSS, Liquid, Vue, Svelte, PHP, Ruby, Kotlin, Swift, shell, PowerShell and SQL. Ranking uses path terms and selected declarations. Outside Rust it also recognizes camelCase parts, simple plurals, Liquid partials, element IDs, leading selectors and template file names. No project parser runs.
- Scans and Git comparisons withhold files that appear to contain credentials, including issued keys, literal assignments, URL logins, private keys and long opaque values. A URL or a variable named `token` alone need not exclude the file. Local Rust discovery additionally applies the source sensitivity check. Context selection and snippet review retain their separate filters. These heuristics can miss secrets. Indexing a file grants no permission to send it to a model.
- Root Git info exclusions and nested `.gitignore`, `.ignore` and `.nisabaignore` files can only reduce access. Patterns are case insensitive. Slash anchoring, simple wildcards and leading or trailing double stars are supported. A wildcard can exclude across separators. Negation never reopens a path. Unsupported ranges, escapes or ambiguous double stars fail closed. Limits are 8 KiB per rule file and 256 active rules. Global user Git rules are outside the scope.

## Cache lifetime

The process keeps one bounded generation in memory for up to five minutes. Each request reads the permitted files and hashes the current bytes. The key binds canonical workspace identity, relative path, content, ignore policy, query, optional `revision`, Git option, limit and engine version. Git status is read again on every requested comparison. Set `revision` when switching revisions or host policies.

Only digests and numeric ranking evidence survive a scan. No prompt, source text, file name or Git content is written to disk by the cache. A checksum guards reuse. A complete successful generation replaces the prior one under one lock. Invalid generations are discarded. Deletions fall out on the next cached scan. `cache` accepts `use` (default), `off` (bypass) and `refresh` (rebuild). Call `{"op":"clear"}` to clear this connection or close it. Standalone CLI calls each start empty.

## Reproduce locally

Run `cargo test --workspace --release --locked --offline` and the Windows developer scripts `benchmarks/repo.py` and `benchmarks/repo_git.py` with an absolute executable path and a fresh JSON output path. The first uses frozen M01 fixtures plus a declaration-heavy variant. The second creates a disposable Git repository. Both run offline.
