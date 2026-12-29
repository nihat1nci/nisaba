# Cross review · Claude Code and Antigravity CLI

Ask two installed clients to review the same files, then keep only findings that quote a real source line. Maestro plans the steps. This host adapter runs the two reviewers. The Rust core still starts no model.

**Preview is the default and makes no model call.** The host chooses the allowed destinations with absolute executable paths. Workspace data cannot add a client. `--run` sends the selected files to the providers behind the clients you name and uses your quota.

## Try it

You need Python 3.12 or later, a trusted [source build](../../docs/rust-core.md#build-and-run) and at least one signed-in client.

```powershell
$review = @('-I','-B','integrations\cross-review\cross_review.py','--nisaba','D:\Tools\nisaba\nisaba.exe',
    '--workspace','D:\Work\Example','--claude',(Get-Command claude).Source,'--agy',(Get-Command agy).Source)
$task = '{"task":{"id":"review-17","revision":"r1","intent":"review","paths":["src/cart.py"]},"objective":"Check the refund rules"}'
$task | python @review
$task | python @review --run
```

Name one client for a single review. Optional flags are `--claude-model`, `--agy-model`, `--language` and `--timeout`. The default timeout is 600 seconds per reviewer. On Windows name the `.exe` itself, because script wrappers can reinterpret the prompt. The exit code is 1 if a reviewer failed or timed out. The other result is kept.

## What happens

1. Nisaba plans the task and validates the paths. Select up to 12 files.
2. The files are copied to a temporary folder together with the workspace's ignore rules and scanned there. If Nisaba withholds any of them, for example because one is ignored or appears to hold a credential, nothing is sent. Links, nested repositories and files over 256 KiB are refused. A separate outbound check screens the selected bytes and prompt for credential-like values, including short assignments and signed URLs. The routed review adapter uses the same check. A rejection withholds the entire request.
3. Each reviewer gets its own copy and runs in plan mode. Claude Code receives only its read tools and no project settings, hooks or MCP servers. Antigravity runs with its terminal sandbox. Unrelated environment variables that look like credentials are removed. A client keeps its own sign-in variables.
4. Every quote is looked up in the original bytes. Wrong line numbers are corrected. Findings without a matching quote are counted in `discarded` with a reason.
5. The temporary copies are deleted. On a timeout the client and its helper processes are stopped first. `copies_removed` reports the outcome.

## Read the result

| Field | Meaning |
| --- | --- |
| `same_place` | Both reviewers quoted lines at most two apart. Compare the two claims. They can still describe different problems. |
| `single` | One reviewer reported it. Neither better nor worse until you check it. |
| `discarded` | Reasons for dropped findings. Their text is not shown. |
| `changed_during_review` | Selected files that changed in the workspace meanwhile. Run the review again. |

A quote must be a whole line or at least 12 characters of one. A match proves that the line exists. It does not prove that the claim is right. Treat all claims as untrusted model output and confirm them with a test or by reading the code. Two models can share a blind spot, so an empty result is not an approval.

## Limits

- Copies protect your files from edits. They are not a sandbox. A client can still use the access its own settings allow, including reads elsewhere and your user-level instructions. Antigravity has no flag here to restrict its read tools, skip your MCP servers or keep the session out of its local history.
- Maestro accepts web route labels such as `app/[slug]/page.tsx`, `app/(shop)/page.tsx` and `routes/$id.tsx`. Paths must stay relative to the approved workspace.
- The credential check is a heuristic. Review the selection before adding `--run`.
- Findings depend on the models. The same files can produce different results.

Run the offline tests with `python -I -B tests/test_cross_review.py <absolute nisaba.exe>`. Fake reviewers replace both clients.
