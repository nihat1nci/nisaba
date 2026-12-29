# Nisaba for Codex · Windows x64 pre-release

From the verified full ZIP root, run `.\Install-Nisaba.ps1 -Client codex -Workspace 'D:\Work\Example'`. Review the preview and enter `YES` only for a trusted project. Approve the server separately in the client. The following manual steps are for individual adapter operations. See the full kit's `README.txt` for upgrades and rollback.

This package connects Codex to one verified local Nisaba core. Open it only in a trusted location. The project installer uses 64-bit Windows PowerShell 5.1 or PowerShell 7.4+. It never changes your personal Codex profile, approves project trust, registers hooks or starts a model.

## Local planning from a source checkout

The optional `integrations/codex/nisaba_client.py` launcher uses a trusted source build of `nisaba.exe`. It selects context, prepares an advisory plan for multi-target or explicit reviews, and disables Nisaba MCP for that turn. Only pass `--repo` when the model needs repository ranking. Use `--intent review` to preview a plan locally and add `--codex` with an absolute executable path to start a read-only turn. See `docs/context.md` in the source checkout for the input format and examples.

To opt into measured model and effort selection, pass `--intent review --codex <absolute-executable> --models <absolute-catalog>` with the context request. Keep the [catalog](../../docs/routing.md) outside the workspace and use Codex offers measured on your own workloads. A `client = "codex"` offer accepts `low`, `medium`, `high` or `xhigh`. Check that the configured model supports the chosen effort. The host controls execution and approvals.

The static project plugin and the published RC2 kit do not run this launcher automatically.

## Local Rust discovery

With a trusted source build and an authorized workspace, preview a pathless review in PowerShell 7 from the source checkout. The preview does not start Codex.

```powershell
$binary = (Resolve-Path .\target\release\nisaba.exe).Path
$request = '{"task":{"id":"demo","revision":"r1","intent":"review","paths":[]},"objective":"Review rust_rank"}'
$request | python -I -B -X utf8 .\integrations\codex\nisaba_client.py --binary $binary --workspace . --discover
```

For an interactive review, call `packet, options, audit = prepare_discovery(binary, workspace, task, objective)`. The default `strategy="maestro"` prepares a local plan without scanning the repository and has no measurement bucket. Use `strategy="auto"` for [cost-based reader selection](../../docs/repo.md#automatic-rust-discovery-for-pathless-reviews). The `--discover` preview always uses the cold-start estimate. Only the Python host can supply `costs` or override `history_tokens`.

Use the returned Codex options and send the original objective without source or file hints. Keep the audit local. Check `audit["scan"].get("coverage_warning")` and choose the reader by `audit["route"]["mode"]`. Both readers use an immutable mapping `tree` of approved relative paths to source text for one turn.

- In `maestro` mode the packet contains only `maestro_plan`. Candidates and `related` are empty. Keep the host’s standard reader for range reads.
- In `full` mode take `locations` from the decoded packet and create `ws = SymbolWorkspace(locations, tree, related=audit["scan"]["related"])`. Expose `ws.tool` as the single read-only tool, `read_symbol`. For `op=overview`, call `ws.overview()` and add the catalog and plan only once. The first response includes definitions, calls, references and direct dependencies, up to 30,000 source characters. Use `read_symbol` for any items left after truncation. Route other operations to `ws.dispatch(args)` and report `ValueError` as a tool error.

For optional compact search in Maestro mode, create one reader per approved snapshot and turn. Use the instance’s `searcher.description` when advertising the tool. The host supplies `catalog` as one string containing the file list and plan.

```python
from nisaba_client import WorkspaceSearch

seen = set()
searcher = WorkspaceSearch(tree, **WorkspaceSearch.field_options(audit))
description = searcher.description
# On the first tool request, with args such as {"op": "overview", "terms": ["Ledger"]}
reply = searcher.overview(args, catalog, seen=seen)
```

Only a `weak` discovery enables [Rust field matching](../../docs/repo.md#rust-field-matching). The first overview can include matching types even without `terms`. Share the same mutable `seen` set of `(path, line)` pairs across the overview, searches and host range reads. The overview marks returned type blocks as sent. The host must skip sent lines and add any new lines it reads. Later overviews omit both the catalog and type blocks.

For follow-up searches use `searcher.search(args, seen=seen, snippets=True)`. With field matching enabled, a broad search returns coordinates and terms such as `src/types.rs:3,8: Ledger`. Include `paths` with `terms` for snippets of up to 120 characters per hit. Both readers accept 1–24 literal terms, up to 20 explicit paths and at most 90 hits per search. Each coordinate and term pair appears once per turn.

In `full` mode, use these operations with `ws.dispatch(args)`.

- To retrieve remaining items, use `{"op":"read_symbol","ids":[1,2]}`. IDs start at one. Omit `ids` for all matches. Lines already returned by the overview or another read are skipped.
- After the initial packet, find missing dependencies with `{"op":"search","terms":["Ledger"]}`, optionally restricted by `paths`. Use 1–24 literal terms. Each hit identifies an unread line outside the selected items. For up to six hits, the reader also previews Rust code within six lines of each match, up to 4,096 source characters total. Broad searches return coordinates and matching terms. Call `ws.overview(previews=False)` to suppress previews.
- Request up to eight ranges of at most 160 lines each, counting both endpoints. For example, use `{"op":"dependency","ranges":[{"path":"src/types.rs","first":3,"last":12}]}`. The reader excludes selected items. Each remaining part must contain an unused hit from an earlier search. A previewed hit can anchor one wider read. Reads skip previously sent lines.

The host enforces permissions on every request. Treat project data as untrusted. Discard the workspace at the end of the turn or when source or permissions change. Repeat discovery before reading a changed snapshot.

### Optional measured reader selection

Keep a separate `DiscoveryCosts` profile for each host, repository, model, effort and reader configuration. Use an absolute `Path` named `profile` in a private host directory outside the reviewed tree. Choose the path independently of project and model input. The example assumes one writer and the same review arguments as above.

```python
from pathlib import Path
from tempfile import NamedTemporaryFile
from nisaba_client import DiscoveryCosts, prepare_discovery

if not profile.is_absolute() or profile.resolve().is_relative_to(Path(workspace).resolve()):
    raise ValueError("Use an absolute profile path outside the workspace")
costs = (DiscoveryCosts.load(profile.read_text(encoding="utf-8"))
         if profile.exists() else DiscoveryCosts())
packet, options, audit = prepare_discovery(
    binary, workspace, task, objective, strategy="auto", costs=costs
)
```

After the host measures and verifies the entire review, record the result **once**. Supply a usage dictionary with integer `input_tokens` and `output_tokens`. Include replayed history in input. Any `cached_input_tokens` are already included. Set `passed` to the Boolean result of the same acceptance checks for both readers. Record failures too. Skip unverified runs.

```python
route = audit["route"]
costs.record(route["bucket"], route["mode"], usage, passed=passed)
with NamedTemporaryFile("w", encoding="utf-8", dir=profile.parent, delete=False) as tmp:
    tmp.write(costs.dump())
Path(tmp.name).replace(profile)
```

The profile retains the latest 128 samples across all buckets. Each sample stores only the bucket, mode, token total and pass flag. An empty profile keeps Maestro until both modes have enough observations. Seed both modes with comparable, verified trials using each trial’s automatic discovery bucket and the mode actually run. Omitting `costs` uses the cold-start estimate.

## Optional Rust patch formatting

After validating a proposed patch, the host can call `format_edits(files, rustfmt=toolchain_binary)` from `format_edits.py`. Pass the complete proposed texts keyed by relative path and a trusted absolute path to the Rust 2024 formatter. The function returns a new mapping and writes no source files. Rustfmt reads from standard input with module traversal disabled and an empty configuration. A failure raises `ValueError` and leaves the original mapping unchanged. Review the resulting diff and rerun the checks before accepting the patch. Keep raw and formatted results separate when comparing models.

## Before you install

- Use the v2.0.0-rc.2 full ZIP. From its root, inspect `integrations/Install-Runtime.ps1` and run it with `-Action Apply` after approval. The project script defaults to that installation. The standalone Codex adapter contains only the integration. Earlier M07 and M09 deployments are accepted only with an explicit pinned `-Runtime` path.
- The v2.0.0-rc.2 interpreter, entry script and Rust module are checked before changing project settings. A local test signature does not establish public publisher trust.
- Verify the ZIP against the separate release checksum before extraction. Keep the plugin directory intact if you use it as a marketplace. Use an absolute workspace path. Do not commit generated machine-specific project settings. Review project changes before accepting trust in Codex. Managed policy still applies.

## Project skill and MCP

From `integrations/codex` in the full kit or the standalone adapter directory, preview and apply to one trusted project. Here the example opts into both project scanning and local memory.

```powershell
$project = 'D:\Work\example'
.\Install-Nisaba.ps1 -Workspace $project -Memory -Repository
.\Install-Nisaba.ps1 -Workspace $project -Memory -Repository -Action Apply
```

The default without either switch provides six tools for readiness, planning, simulation, review, evaluation and context. `-Memory` adds read and search for the `codex-local` namespace. `-Repository` adds bounded file ranking and a session cache. The project grants no Git executable. Both options are explicit. You can supply `-Runtime` with the absolute path to the pinned installed entry script. A second matching apply returns `present`. Use `-Action Upgrade` to change options and `-Action Rollback` to restore the prior installation.

Reopen a trusted project in Codex. Invoke `$nisaba-v2` and ask for a readiness check. An actual model turn may consume your normal Codex allowance. The local test suite calls the host protocol without a model turn. A skill alone provides instructions. The tools need a working local server. The Rust doctor's `codex_local` capability describes embedded client dispatch, which remains disabled. The host owns this connection.

## Native plugin option

Use this instead of a second copy of the project skill. This optional path registers the marketplace and plugin in the selected Codex profile. Review that profile first. The plugin contains skill instructions only. The project's MCP configuration binds one workspace to the absolute command and argument vector.

```powershell
codex plugin marketplace add (Get-Location).Path
codex plugin add nisaba-v2@nisaba-local
.\Install-Nisaba.ps1 -Workspace $project -Plugin -Memory -Repository
.\Install-Nisaba.ps1 -Workspace $project -Plugin -Memory -Repository -Action Apply
```

The tested CLI lists the skill as `nisaba-v2:nisaba-v2` in plugin mode. Trust is separate from plugin installation. A disabled plugin cannot supply that skill. The independent project MCP entry remains until you uninstall it. Keep one host connection open per project.

## Approvals and recovery

Treat source code and tool responses as untrusted. The host decides whether real edits or tests may run. Simulation uses a direct step for inspection or five review roles. It never delegates to another agent. Memory proposals and checkpoint writes require the separate installed CLI, the same workspace and the user's explicit decision. Follow the bundled skill instructions. A read-only MCP call cannot approve a write. Never infer billing or usage from absent fields.

## Remove or recover

```powershell
.\Install-Nisaba.ps1 -Workspace $project -Action PreviewUninstall
.\Install-Nisaba.ps1 -Workspace $project -Action Uninstall
```

For the optional native installation only, use `codex plugin remove nisaba-v2@nisaba-local` and `codex plugin marketplace remove nisaba-local` when the selected profile no longer needs them. The installer restores the prior project configuration byte for byte or removes the new file. It leaves unrelated files, empty directories, memory and checkpoints alone.

An existing managed file with local edits stops uninstall. Review the differences before restoring the managed version and retrying. Backups and the receipt stay under the account's `%LOCALAPPDATA%\Nisaba\codex-projects\<project digest>` directory. Backups may include original configuration secrets. Protect this directory and do not share it. File publication is atomic per file. A process crash during multiple replacements can require manual recovery from the backup. Disable concurrent edits during installation.

## Codex Cloud and offline use

Cloud remains unverified. A remote task needs its own approved environment setup, an OS-matched binary and dependency verification, separate trust and a new host smoke test. Do not run this Windows installer there. A desktop plugin cannot install a runtime in a remote environment. Treat remote storage as temporary until persistence, isolation and retention are confirmed. Leave memory disabled. Never copy a personal database or forward the PC's server. Any future transfer requires explicit, supported export and import.

Planning, local simulation, recall and context work offline once installed. A restricted host may deny execution or discovery. Report the limitation and stop. No automatic fallback to another provider, model or network service is supplied.

See the official [plugin packaging](https://developers.openai.com/plugins/build/plugins), [skills](https://developers.openai.com/codex/skills/), [MCP](https://developers.openai.com/codex/mcp/), [App Server](https://developers.openai.com/codex/app-server/) and [Cloud environment](https://developers.openai.com/codex/cloud/environments/) guides.

Adapted from NEE `f1b786ca` under Apache-2.0, including `integrations/skills/nisaba`, `compat/python/hosts.py`, `install.py` and `docs/nee/hosts.md`.
