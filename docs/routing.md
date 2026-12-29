# Model and effort routing · source preview

Maestro can recommend which model and effort should do each read of a task. **A cheaper model needs recorded trials that match the strong one. Otherwise the strong one keeps the work.**

The Rust core only decides. It is offline, starts no client and grants no delegation. A separate host adapter can carry out the recommendation when you ask it to. Routing is not part of the signed v2.0.0-rc.2 kit.

## What goes to a model

| Step | Done by | Why |
| --- | --- | --- |
| Planner, file search | Nisaba | The dependency graph and the ranking are local. |
| Executor, security reviewer | Recommended model and effort | These steps need judgement. |
| Verifier, reviewer | Nisaba | Checking a quote against the file and merging findings are exact operations. |
| Build fix, publication | The host | They need approval and are never routed. |

One call can cover both read roles, so the router compares whole calls. It picks the cheapest set of at most two calls that covers every role.

## The rule

An offer replaces the baseline for a role only if all of these checks pass.

- Both have at least 10 trials for this role, and the offer's pass rate is not lower.
- The offer passed at least once and costs at least 10% less. The complete set of calls must also cost at least 10% less.
- The task is no larger than the largest input in both sets of trials.

`reason` reports `measured`, `no_cheaper_equal`, `outside_measured_size`, `insufficient_samples` or `baseline_not_measured`. The last two distinguish too few alternative trials from missing or insufficient baseline trials. Ten passes in a row still allow a true failure rate of about 26% at 95% confidence. Add trials before you rely on a close result.

## The catalog

The catalog belongs to the host. It must be an absolute path outside the workspace, so a project under review cannot choose the model that reads it or raise its cost. Unknown keys, duplicate names, unsafe model names and impossible counts are refused.

```toml
schema = 1
baseline = "opus-high"

[[offer]]
id = "opus-high"
client = "claude"        # also "agy" or "codex"
model = "claude-opus-5-6"
effort = "high"          # low, medium, high, xhigh, max
executor = { samples = 24, passed = 24, micros = 21000, max_bytes = 24000 }
security_reviewer = { samples = 24, passed = 24, micros = 21000, max_bytes = 24000 }
```

`micros` is the mean reported cost of one call in millionths of a US dollar. An offer without trials is never recommended, except as the baseline. Antigravity CLI reports tokens but no cost, so its offers need a cost that you enter yourself.

[models.example.toml](../models.example.toml) contains historical, location-only measurements with size filtering. Use it to learn the format and measure your own workload before deployment. The [Codex host](../integrations/codex/README.md) handles `codex` recommendations. The routed review adapter below supports only `claude` and `agy`.

```powershell
'{"id":"review-17","revision":"r1","intent":"review","input_bytes":4200}' | nisaba route --models D:\Tools\nisaba\models.toml --workspace D:\Work\Example
nisaba mcp --stdio --models D:\Tools\nisaba\models.toml
```

The second command adds a read-only `nisaba_route` tool. Without `--models` the tool does not exist. `--baseline` returns the strong route for a host that escalates.

## Run a routed review

[routed_review.py](../integrations/routing/routed_review.py) is an opt-in host adapter. **Preview is the default and makes no model call.** `--run` sends the selected files to the provider and uses your quota.

```powershell
$review = @('-I','-B','integrations\routing\routed_review.py','--nisaba','D:\Tools\nisaba\nisaba.exe',
    '--models','D:\Tools\nisaba\models.toml','--workspace','D:\Work\Example','--claude',(Get-Command claude).Source)
$task = '{"task":{"id":"review-17","revision":"r1","intent":"review"},"objective":"Review the refund rules"}'
$task | python @review
$task | python @review --run
```

1. Without `paths` Nisaba's local scan selects up to four matching files and up to two files that define what they call.
2. The [cross review](../integrations/cross-review/README.md) checks apply to every file, including any explicit paths. The host authorizes client executables and checks the objective and final outbound prompt. Ignored files and apparent credentials stop the run.
3. The text goes inline into one request. Claude Code gets no tools, project settings, MCP servers or session, and writes no prompt cache that nobody would read. A random tag marks the untrusted text.
4. Findings without a matching quote are dropped. If a cheap call fails, returns only such findings or is answered by another model, the strong model gets one attempt. The cheap call may use at most half of `--max-usd`, and an unknown cost counts as all of that half. Antigravity CLI cannot enforce a cost limit, so its offers also need `--allow-unmetered`.
5. The report lists every attempt with the token counts and cost that the client reported. Unknown values stay null.

`complete` requires a completed final attempt for every role. A response with findings but no verifiable quote is marked `unverified`. A genuine empty list remains valid. The reviewer still needs to check each claim.

## Current grading and evidence

The `exact-claim-v2` benchmark uses only synthetic projects, including its filler files. A probe checks each of 36 planted defects against the broken and repaired implementation. The answer key stays outside the model input.

For a broken case, a finding needs a checked quote on the exact defect line or an explicitly listed alternative. The same English claim must match separate, case-specific patterns for the mechanism and its effect. Up to two other accepted findings are allowed. A clean trial fails on any finding, including an invalid quote. These checks are heuristics. Valid paraphrases can be missed and matching words alone cannot prove an explanation. Inspect the raw claims before adopting a route.

`report` separates each scoring version and split. `train` contains eight calibration projects. Six `held` projects informed the change to file selection. The four `fresh` projects arrived afterwards. Legacy logs keep their original counts, are labelled `legacy-location` and do not receive current pass scores. `catalog` requires priced, comparable training trials scored with the current metric. Repeated rows with the same case, variant, offer and repetition are invalid.

## Historical results under legacy-location

Claude Code 2.1.337 on one Windows machine, 25 December 2026. Costs are the list prices that the client reports. A subscription is not billed per call.

These tables were supplied with the original integration. The original [cases](../benchmarks/routing_cases.py) had one functional and one security defect each. A finding within one line of a listed location earned credit regardless of the explanation. Even repaired projects allowed two unrelated findings. Raw trials were not included. These numbers do not establish current grading accuracy or transfer to Codex coding tasks.

**Choosing a model.** Eight offers, 24 trials each on 8 train projects. A third of the trials hid the defect in 22 KB of other code.

| Offer | Passed, correctness | Passed, security | Mean cost |
| --- | ---: | ---: | ---: |
| Opus 5.6 high (baseline) | 24 | 24 | $0.0291 |
| Opus 5.6 medium | 24 | 24 | $0.0259 |
| Opus 5.6 low | 24 | 24 | $0.0256 |
| Sonnet 5.6 medium | 24 | 24 | $0.0141 |
| **Sonnet 5.6 low** | **24** | **24** | **$0.0132** |
| Haiku 5.5 high | 20 | 20 | $0.0017 |
| Haiku 5.5 medium | 19 | 20 | $0.0012 |
| Haiku 5.5 low | 21 | 22 | $0.0010 |

Haiku is far cheaper and found 94 of 96 defects, but it reported more unrelated points than the limit allows. The historical catalog selected Sonnet at low effort.

**Comparing whole reviews.** The original summary pooled six previously seen and four fresh projects. Each setup ran three broken trials and one repaired trial per project.

| Setup | Defects found | Tokens | Cost | Relative cost (95% interval) | Median time |
| --- | ---: | ---: | ---: | ---: | ---: |
| Opus high on its own with read tools | 60 / 60 | 23,710 | $0.0689 | 1 | 11.2 s |
| Opus high, files selected by Nisaba | 60 / 60 | 3,124 | $0.0231 | 0.33 (0.24–0.51) | 6.6 s |
| **Routed: Sonnet low, files selected by Nisaba** | **60 / 60** | **2,961** | **$0.0093** | **0.13 (0.10–0.19)** | **5.0 s** |

Tokens include cache reads, which are cheap: 17,112 of the 23,710 in the first row. Compare the cost column. Most of the saving comes from local file selection, a request without tools and no unused cache write. Routing then cuts the remaining cost by another 60%.

The first comparison on six projects found 33 of 36 defects with Nisaba's selection. Both models missed the same defect, because the scan had not selected the file that defines the clock unit. That led to `related` files in the [scan](repo.md). Four projects were written afterwards to check the change on new material. The table above uses the final code. The first run is not part of it.

## Limits of these numbers

- The projects are small and synthetic. A larger repository makes file selection harder. Nothing here predicts the result on your code.
- The interval resamples the ten projects. It covers this kind of task and not other languages, sizes or defect types.
- All setups found every planted defect in the final run, so the comparison cannot rank their quality any further.
- Evidence ends at 22 KB. Larger tasks stay with the strong model until you measure them.
- Models change. Repeat the calibration after a model or client update.

## Collect new evidence

Calibration and comparison print the number of trials and stop unless `--run` is given. Running these commands with `--run` uses quota. The historical calibration cost $2.68 at list price, all runs together about $8. Current prompts, prices and grading can differ. Raw trials are written to a new file. Save and inspect the emitted TOML outside the workspace before the comparison.

```powershell
python -I -B benchmarks\routing_cases.py
python -I -B benchmarks\routing.py calibrate --trials calibration.jsonl --nisaba $nisaba --claude $claude --run
python -I -B benchmarks\routing.py catalog --trials calibration.jsonl
python -I -B benchmarks\routing.py compare --split fresh --reps 3 --models D:\Tools\nisaba\models.toml --trials fresh.jsonl --nisaba $nisaba --claude $claude --run
python -I -B benchmarks\routing.py report --trials fresh.jsonl
python -I -B tests\test_routing.py $nisaba
```
