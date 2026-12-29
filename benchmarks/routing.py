"""Measure model and effort choices on projects with known defects, then compare whole reviews.

calibrate  run every offer on the train cases through the real routed review
catalog    turn those trials into the TOML evidence that the router reads
compare    on held-out cases: an agent on its own, the strong model with Nisaba, and routing
report     summarize raw trials without calling a model

calibrate and compare print the planned number of calls. They only start a client with --run and use your quota.
Costs are the list prices that Claude Code reports. A subscription is not billed per call.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import random
import re
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time

HERE = Path(__file__).resolve()
sys.path[:0] = [str(HERE.parent), str(HERE.parents[1] / "integrations/routing"),
                str(HERE.parents[1] / "integrations/cross-review")]
import cross_review as cr
import routed_review as rr
from routing_cases import CASES, EXECUTOR, SECURITY, EXPLANATIONS, build, verify

METRIC = "exact-claim-v2"
SPLIT = {case["id"]: case["split"] for case in CASES}
SEED = 20261225
ROLES = (EXECUTOR, SECURITY)
MAX_OTHER = 2  # Unplanted findings per trial. Fixed before the runs, so reporting every line cannot pass.
BASELINE = "opus-high"
OFFERS = {
    "opus-high": ("claude-opus-5-6", "high"), "opus-medium": ("claude-opus-5-6", "medium"),
    "opus-low": ("claude-opus-5-6", "low"),
    "sonnet-medium": ("claude-sonnet-5-6", "medium"), "sonnet-low": ("claude-sonnet-5-6", "low"),
    "haiku-high": ("claude-haiku-5-5", "high"), "haiku-medium": ("claude-haiku-5-5", "medium"),
    "haiku-low": ("claude-haiku-5-5", "low"),
}
ARMS = ("agent", "packet", "routed")


def offer_toml(name, trials=None):
    model, effort = OFFERS[name]
    text = f'[[offer]]\nid = "{name}"\nclient = "claude"\nmodel = "{model}"\neffort = "{effort}"\n'
    for role, row in (trials or {}).items():
        text += role + " = { " + ", ".join(f"{k} = {v}" for k, v in row.items()) + " }\n"
    return text


def grade(findings, key, case_id=None):
    """Require a checked source line and a case-specific English cause and effect in one claim."""
    found = dict.fromkeys((role for role, _, _ in key), False)
    rules = dict(zip(ROLES, EXPLANATIONS.get(case_id, ())))
    other = 0
    for finding in findings:
        claims = finding.get("claim", "")
        if not isinstance(claims, list):
            claims = [claims]
        for role, path, lines in key:
            if role not in rules or finding["path"] != path or finding["line"] not in lines:
                continue
            if any(isinstance(text, str) and all(re.search(pattern, text, re.I) for pattern in rules[role])
                   for text in claims):
                found[role] = True
                break
        else:
            other += 1
    return {"found": found, "other": other}


def passed(row, role):
    """Clean projects allow no claims, including discarded quotes."""
    if row["status"] != "completed":
        return False
    if row["variant"] == "clean":
        return not (row["other"] or row.get("dropped") or row.get("findings"))
    return row["other"] <= MAX_OTHER and row["found"].get(role, False)


def run_agent(claude, workspace, objective, timeout, usd):
    """The strong model on its own: whole project, read tools, default system prompt and the same question."""
    model, effort = OFFERS[BASELINE]
    prompt = "\n".join([
        "Review this project. Objective: " + objective, "Look for:", *("- " + rr.DUTIES[role] for role in ROLES),
        "Find the relevant files yourself. Report only real defects you can point to. An empty list is a valid result. "
        "For each finding copy one exact, complete source line into quote.",
        "Write each claim in English, in one or two sentences."])
    cr.check_outbound(prompt)
    args = [claude, "-p", "--model", model, "--effort", effort, "--tools", "Read,Grep,Glob", "--strict-mcp-config",
            "--setting-sources", "", "--no-session-persistence", "--output-format", "json", "--json-schema",
            cr._encode(cr.SCHEMA), "--max-budget-usd", f"{usd:.4f}"]
    start = time.monotonic()
    row = {"status": "failed", "findings": [], "usage": rr.read_usage({}, "claude")}
    try:
        output, code = cr._launch(args, prompt.encode(), workspace, cr._environment("claude"), timeout)
        reply = json.loads(output)
        row["usage"] = rr.read_usage(reply, "claude")
        if not isinstance(reply.get("modelUsage"), dict) or model not in reply["modelUsage"]:
            row["status"] = "other_model"
        else:
            found = (reply.get("structured_output") or {})["findings"]
            if not code and isinstance(found, list):
                row.update(status="completed", findings=found[:cr.MAX_FINDINGS])
    except subprocess.TimeoutExpired:
        row["status"] = "timed_out"
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    row["seconds"] = round(time.monotonic() - start, 1)
    return row


def trial(opts, spec, folder):
    """One fresh project per trial. The answer key never leaves this process."""
    case = next(c for c in CASES if c["id"] == spec["case"])
    files, key = build(case, clean=spec["variant"] == "clean")
    workspace = folder / "project"
    for text in files.values():
        cr.check_outbound(text)
    for name, text in files.items():
        target = workspace / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    lines = {name: [" ".join(row.split()) for row in text.splitlines()] for name, text in files.items()}
    row = dict(spec)
    if spec["arm"] == "agent":
        answer = run_agent(str(opts.claude), workspace, case["objective"], opts.timeout, opts.call_usd)
        accepted, dropped = rr.checked(answer, lines)
        row.update(status=answer["status"], usage=[answer["usage"]], seconds=answer["seconds"], offers=[BASELINE],
                   micros=answer["usage"]["micros"], dropped=len(dropped), selected=None, input_bytes=None)
    else:
        models = opts.models
        if spec["arm"] != "routed":
            models = folder / "models.toml"
            name = spec.get("offer", BASELINE)
            models.write_text(f'schema = 1\nbaseline = "{name}"\n' + offer_toml(name), encoding="utf-8")
        task = {"id": f"{spec['case']}-{spec['rep']}", "revision": spec["variant"], "intent": "review"}
        if spec["variant"] == "wide":
            task["paths"] = list(files)
        start = time.monotonic()
        report = rr.routed_review(opts.nisaba, workspace, models, {"task": task, "objective": case["objective"]},
                                  {"claude": str(opts.claude)}, run=True, timeout=opts.timeout, max_usd=opts.call_usd)
        accepted = report["findings"]
        row.update(status="completed" if report["complete"] else "incomplete",
                   usage=[a["usage"] for a in report["attempts"]], seconds=round(time.monotonic() - start, 1),
                   offers=[a["offer"] for a in report["attempts"]], micros=report["total_micros"],
                   dropped=len(report["discarded"]), selected=report["files"],
                   input_bytes=report["routing"]["input_bytes"], reason=report["routing"]["reason"])
    row.update(grade(accepted, key, case["id"]), findings=[{k: f[k] for k in ("path", "line", "claim")} for f in accepted],
               right_files=None if row["selected"] is None else set(case["files"]) <= set(row["selected"]))
    return row


def execute(opts, specs, target):
    """Shuffled, append-only and bounded by a total cost. An existing file is never overwritten."""
    random.Random(SEED).shuffle(specs)
    guard, spent, skipped, limit = threading.Lock(), [0], [0], round(opts.call_usd * 1_000_000)
    with target.open("x", encoding="utf-8", newline="\n") as out, ThreadPoolExecutor(opts.workers) as pool:
        def work(spec):
            with guard:
                # Reserve the full limit of a trial, so parallel trials cannot pass the total together.
                if spent[0] + limit > opts.max_usd * 1_000_000:
                    skipped[0] += 1
                    return
                spent[0] += limit
            try:
                with TemporaryDirectory(prefix="nisaba-trial-", ignore_cleanup_errors=True) as name:
                    row = trial(opts, spec, Path(name).resolve())
            except (ValueError, OSError, subprocess.TimeoutExpired) as error:
                row = dict(spec, status="error", error=type(error).__name__, micros=None, usage=[], seconds=0.0,
                           found={} if spec["variant"] == "clean" else dict.fromkeys(ROLES, False), other=0,
                           findings=[], selected=None, right_files=False, input_bytes=0)
            row["metric"] = METRIC
            with guard:
                # An unknown cost keeps the reservation.
                spent[0] -= 0 if row["micros"] is None else limit - row["micros"]
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
                out.flush()
        list(pool.map(work, specs))
    print(f"{len(specs) - skipped[0]} trials, {skipped[0]} skipped by the cost limit, "
          f"list price at most ${spent[0] / 1_000_000:.2f}")


def load(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def evidence(rows, offer):
    """Trials that the router may use. Every offer needs the same cases as the baseline and known costs."""
    def matching(name, wide=None):
        return [r for r in rows if r["offer"] == name and (wide is None or (r["variant"] == "wide") == wide)]

    def place(row):
        return row["case"], row["variant"], row["rep"]
    mine, base = matching(offer), matching(BASELINE)
    if (not mine or sorted(map(place, mine)) != sorted(map(place, base))
            or len({place(r) for r in mine}) != len(mine)
            or any(r.get("metric") != METRIC or SPLIT.get(r["case"]) != "train"
                   or type(r["micros"]) is not int or r["micros"] <= 0 or not r["input_bytes"]
                   for r in mine + base)):
        return None
    out = {}
    for role in ROLES:
        # Success on small inputs must not vouch for large ones. Drop the large trials if the offer is worse there.
        large = [sum(passed(r, role) for r in matching(name, wide=True)) for name in (offer, BASELINE)]
        used = mine if large[0] >= large[1] else matching(offer, wide=False)
        if not used:
            return None
        out[role] = {"samples": len(used), "passed": sum(passed(r, role) for r in used),
                     "micros": round(statistics.mean(r["micros"] for r in used)),
                     "max_bytes": max(r["input_bytes"] for r in used)}
    return out


def catalog(rows):
    if not evidence(rows, BASELINE):
        raise ValueError("A priced baseline from current training trials is required")
    text = (f"# {METRIC}. Measured by benchmarks/routing.py on synthetic train cases. Costs are list prices in millionths of a "
            f'dollar.\nschema = 1\nbaseline = "{BASELINE}"\n')
    for name in OFFERS:
        trials = evidence(rows, name)
        if trials:
            text += "\n" + offer_toml(name, trials)
    return text


def interval(pairs, seed=SEED, rounds=10_000):
    """95% bootstrap interval of the cost ratio. Resamples cases, because repeats of a case are not independent."""
    cases = sorted({case for case, _, _ in pairs})
    pick = random.Random(seed)
    ratios = []
    for _ in range(rounds):
        drawn = [pair for case in pick.choices(cases, k=len(cases)) for pair in pairs if pair[0] == case]
        ratios.append(sum(b for _, _, b in drawn) / sum(a for _, a, _ in drawn))
    ratios.sort()
    return ratios[int(rounds * .025)], ratios[int(rounds * .975)]


def summary(rows, field):
    out = {}
    for name in dict.fromkeys(r[field] for r in sorted(rows, key=lambda r: (list(OFFERS) + list(ARMS)).index(r[field]))):
        mine = [r for r in rows if r[field] == name]
        broken = [r for r in mine if r["variant"] != "clean"]
        # A mean over trials with unknown usage would look cheaper than it was. Report null instead.
        known = all(r["micros"] is not None for r in mine)
        fields = ("input", "cache_write", "cache_read", "output")
        counts = all(r["usage"] and all(u.get(k) is not None for u in r["usage"] for k in fields) for r in mine)
        tokens = {k: round(statistics.mean(sum(u[k] or 0 for u in r["usage"]) for r in mine))
                  for k in fields} if counts else None
        out[name] = {
            "trials": len(mine), "completed": sum(r["status"] == "completed" for r in mine),
            "defects_found": sum(sum(r["found"].values()) for r in broken), "defects": 2 * len(broken),
            "other_findings": sum(r["other"] for r in mine),
            "passed": ({role: sum(passed(r, role) for r in mine) for role in ROLES}
                       if all(r.get("metric") == METRIC for r in mine) else None),
            "mean_tokens": dict(tokens, total=sum(tokens.values())) if counts else None,
            "mean_micros": round(statistics.mean(r["micros"] for r in mine)) if known else None,
            "unknown_cost": sum(r["micros"] is None for r in mine),
            "median_seconds": statistics.median(r["seconds"] for r in mine),
            "right_files": None if mine[0]["right_files"] is None else sum(r["right_files"] for r in mine)}
    if field == "arm" and "agent" in out:
        cost = {(r["arm"], r["case"], r["variant"], r["rep"]): r["micros"] for r in rows}
        for name in out:
            pairs = [(k[1], cost.get(("agent", *k[1:])), v) for k, v in cost.items() if k[0] == name]
            pairs = [pair for pair in pairs if None not in pair and pair[1] > 0]
            if not pairs:
                continue
            low, high = interval(pairs)
            out[name]["cost_vs_agent"] = {"pairs": len(pairs), "ratio": round(sum(b for _, _, b in pairs) / sum(a for _, a, _ in pairs), 4),
                                          "ci95": [round(low, 4), round(high, 4)]}
    return out


def grouped_summary(rows):
    """Never pool older location-only scores or previously seen projects with fresh cases."""
    groups = {}
    for row in rows:
        metric = row.get("metric", "legacy-location")
        groups.setdefault((metric, SPLIT.get(row["case"], "unknown")), []).append(row)
    return [{"metric": metric, "split": split,
             "results": summary(group, "offer" if "offer" in group[0] else "arm")}
            for (metric, split), group in groups.items()]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("calibrate", "catalog", "compare", "report"))
    parser.add_argument("--trials", type=Path, required=True, help="JSONL file. New for runs, existing otherwise")
    parser.add_argument("--nisaba", type=Path)
    parser.add_argument("--claude", type=Path)
    parser.add_argument("--models", type=Path, help="Measured catalog for compare")
    parser.add_argument("--split", choices=("held", "fresh"), default="held")
    parser.add_argument("--arms", nargs="+", choices=ARMS, default=ARMS)
    parser.add_argument("--reps", type=int, default=1, choices=range(1, 11))
    parser.add_argument("--workers", type=int, default=4, choices=range(1, 9))
    parser.add_argument("--timeout", type=int, default=240)
    parser.add_argument("--call-usd", type=float, default=0.5, help="Limit for one trial")
    parser.add_argument("--max-usd", type=float, default=5.0, help="Stop starting trials after this list-price total")
    parser.add_argument("--run", action="store_true")
    opts = parser.parse_args()
    if opts.command == "catalog":
        rows = load(opts.trials)
        if not rows or any(r.get("arm") != "calibrate" for r in rows) or not evidence(rows, BASELINE):
            parser.error("Use current, priced calibration trials with a baseline and training cases only")
        left_out = [name for name in OFFERS if evidence(rows, name) is None]
        if left_out:
            sys.stderr.write("No complete, comparable evidence for: " + ", ".join(left_out) + "\n")
        sys.stdout.write(catalog(rows))
        return
    if opts.command == "report":
        rows = load(opts.trials)
        print(json.dumps(grouped_summary(rows), indent=2))
        return
    plan = [("broken", rep) for rep in range(opts.reps)] + [("clean", 0)]
    if opts.command == "calibrate":
        plan = [(variant, rep) for variant in ("broken", "wide", "clean") for rep in range(opts.reps)]
        specs = [dict(arm="calibrate", offer=offer, case=case["id"], variant=variant, rep=rep) for offer in OFFERS
                 for case in CASES if case["split"] == "train" for variant, rep in plan]
    else:
        specs = [dict(arm=arm, case=case["id"], variant=variant, rep=rep) for arm in opts.arms
                 for case in CASES if case["split"] == opts.split for variant, rep in plan]
    print(f"{len(specs)} trials planned")
    if not opts.run:
        print("Nothing was started. Add --run to use your quota.")
        return
    if not opts.nisaba or not opts.claude or opts.command == "compare" and not opts.models:
        parser.error("--run needs --nisaba and --claude, and compare needs --models")
    if not 0.0004 <= opts.call_usd <= 20 or not 0 < opts.max_usd < float("inf"):
        parser.error("Use --call-usd between 0.0004 and 20 and a positive finite --max-usd")
    cr.check_executable(opts.claude)
    cr.check_executable(opts.nisaba)
    verify()
    execute(opts, specs, opts.trials)


if __name__ == "__main__":
    main()
