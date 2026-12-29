"""Offline tests for the routed review and its measurements. A fake client replaces every model call.

python -I -B tests/test_routing.py <absolute nisaba executable>
"""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / name) for name in ("benchmarks", "integrations/routing", "integrations/cross-review")]
import cross_review as cr
import routed_review as rr
import routing as bench
from routing_cases import CASES, build

BINARY = None
SOURCE = "def ledger_total(rows):\n    total = 0\n    for row in rows[1:]:\n        total += row\n    return total\n"
FAKE = """import json, os, sys
offer, prompt = sys.argv[1], sys.stdin.read()
mode = json.loads(os.environ['FAKE_MODES']).get(offer, 'good')
row = lambda line, quote: {'path': 'src/ledger.py', 'line': line, 'severity': 'high', 'claim': offer, 'quote': quote}
found = {'good': [row(1, 'for row in rows[1:]:')], 'invented': [row(1, 'not in the file')], 'empty': []}.get(mode, [])
if mode == 'crash': sys.exit('account detail')
served = 'surprise-model' if mode == 'rerouted' else 'model-' + offer
cost = None if mode == 'unpriced' else 0.01
if mode == 'unpriced': found = [row(1, 'not in the file')]
if mode == 'echo': found = [dict(row(1, 'total = 0'), claim=prompt[:900])]
print(json.dumps({'structured_output': {'findings': found}, 'modelUsage': {served: {}}, 'total_cost_usd': cost,
                  'usage': {'input_tokens': 5, 'cache_creation_input_tokens': 0, 'cache_read_input_tokens': 0,
                            'output_tokens': 7}}))
"""


def offer(name, samples, passed, micros, size=9000):
    trials = f"{{ samples = {samples}, passed = {passed}, micros = {micros}, max_bytes = {size} }}"
    return (f'[[offer]]\nid = "{name}"\nclient = "claude"\nmodel = "model-{name}"\neffort = "low"\n'
            f"executor = {trials}\nsecurity_reviewer = {trials}\n")


class Routing(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="nisaba-routing-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "proje İş"
        self.put("src/ledger.py", SOURCE)
        self.put("src/other.py", "def unrelated(): pass\n")
        self.models = self.root / "models.toml"
        self.catalog(offer("strong", 12, 12, 9000), offer("small", 12, 12, 100))
        fake = self.root / "fake.py"
        fake.write_text(FAKE, encoding="utf-8")
        original = rr._command
        self.addCleanup(setattr, rr, "_command", original)
        self.commands = []

        def command(call, exe, prompt, usd):
            self.commands.append((call["offer"], usd))
            return [exe, "-I", str(fake), call["offer"]], prompt.encode()
        rr._command = command
        self.modes()

    def put(self, name, text):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    def catalog(self, *offers):
        self.models.write_text('schema = 1\nbaseline = "strong"\n' + "".join(offers), encoding="utf-8")

    def modes(self, **modes):
        os.environ["FAKE_MODES"] = json.dumps(modes)

    def review(self, paths=None, objective="Review the ledger total", intent="review", **options):
        task = {"id": "r-1", "revision": "r1", "intent": intent, **({"paths": paths} if paths else {})}
        return rr.routed_review(BINARY, self.project, self.models, {"task": task, "objective": objective},
                                {"claude": sys.executable}, **{"run": True, "timeout": 30, **options})

    def test_preview_selects_files_and_model_without_a_call(self):
        report = self.review(run=False)
        self.assertEqual((report["files"], report["selected_by"]), (["src/ledger.py"], "nisaba_scan"))
        self.assertEqual(report["routing"]["calls"][0]["offer"], "small")
        self.assertEqual(report["local_steps"], ["planner", "verifier", "reviewer"])
        self.assertEqual(self.commands, [])
        with self.assertRaisesRegex(ValueError, "Name the paths"):
            self.review(objective="xylophone", run=False)

    def test_cheap_success_is_checked_and_not_escalated(self):
        report = self.review()
        self.assertTrue(report["complete"] and report["copies_removed"])
        self.assertEqual([(f["line"], f["claim"]) for f in report["findings"]], [(3, "small")])
        self.assertEqual([a["offer"] for a in report["attempts"]], ["small"])
        self.assertEqual(report["total_micros"], 10_000)
        self.modes(small="empty")
        clean = self.review()
        self.assertEqual((clean["findings"], len(clean["attempts"])), ([], 1))

    def test_unusable_answers_escalate_once_to_the_strong_model(self):
        for mode in ("crash", "invented", "rerouted"):
            self.modes(small=mode)
            report = self.review()
            self.assertEqual([a["offer"] for a in report["attempts"]], ["small", "strong"], mode)
            self.assertEqual([f["claim"] for f in report["findings"]], ["strong"])
            self.assertNotIn("account detail", json.dumps(report))
        self.modes(small="crash", strong="crash")
        report = self.review()
        self.assertFalse(report["complete"])
        self.assertEqual(len(report["attempts"]), 2)
        self.assertIsNone(report["total_micros"])

    def test_escalation_stays_inside_the_cost_limit(self):
        self.modes(small="invented")
        self.assertEqual(len(self.review(max_usd=0.01)["attempts"]), 1)
        self.commands.clear()
        self.review(max_usd=0.03)
        self.assertEqual([round(usd, 4) for _, usd in self.commands], [0.015, 0.02])
        # An unknown cost counts as the whole limit of the first call.
        self.commands.clear()
        self.modes(small="unpriced")
        self.assertIsNone(self.review(max_usd=0.03)["total_micros"])
        self.assertEqual([round(usd, 4) for _, usd in self.commands], [0.015, 0.015])

    def test_unmeasured_size_and_missing_evidence_use_the_strong_model(self):
        self.catalog(offer("strong", 12, 12, 9000), offer("small", 12, 12, 100, size=50))
        report = self.review()
        self.assertEqual((report["routing"]["reason"], report["attempts"][0]["offer"]),
                         ("outside_measured_size", "strong"))
        self.catalog(offer("strong", 12, 12, 9000), offer("small", 5, 5, 100))
        self.assertEqual(self.review()["attempts"][0]["offer"], "strong")

    def test_only_cleared_files_reach_the_prompt(self):
        self.modes(small="echo")
        sent = self.review()["findings"][0]["claim"]
        self.assertIn("ledger_total", sent)
        self.assertNotIn("unrelated", sent)
        tag = sent.splitlines()[0].removeprefix("File tag: ")
        self.assertIn(f'<{tag} path="src/ledger.py">', sent)
        self.assertNotEqual(tag, self.review()["findings"][0]["claim"].splitlines()[0].removeprefix("File tag: "))
        self.put("src/settings.py", "api_key = 'private_marker'\n")
        with self.assertRaises(ValueError) as caught:
            self.review(paths=["src/settings.py"])
        self.assertNotIn("private_marker", str(caught.exception))
        self.models.write_text(self.models.read_text(encoding="utf-8").replace('"claude"', '"agy"'), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "needs the agy"):
            self.review()
        self.catalog(offer("strong", 12, 12, 9000), offer("small", 12, 12, 100))
        for intent in ("change", "publish"):
            with self.assertRaises(ValueError):
                self.review(paths=["src/ledger.py"], intent=intent)
        inside = self.project / "models.toml"
        inside.write_bytes(self.models.read_bytes())
        self.models = inside
        with self.assertRaisesRegex(ValueError, "denied"):
            self.review()

    def test_route_paths_and_dependencies(self):
        for part in ("[slug]", "(group)", "$id"):
            path = f"app/{part}/page.tsx"
            self.put(path, "export function reviewCart() { return 0; }")
            self.assertRegex(path, rr.LABEL)
            self.assertIn(path, rr.select(BINARY, self.project, "review cart"))
        for bad in ("app/../page.tsx", "app/./page.tsx", "/absolute", "app/a./x", "x" * 65):
            self.assertIsNone(rr.LABEL.fullmatch(bad))
        self.put("main.py", "from clock import read_time\ndef expire_cart_session(cart):\n    return read_time() - cart.created > 3600\n")
        self.put("clock.py", "def read_time():\n    return 2700\n")
        for query in ("expire_cart_session", "expire_cart_session clock", "expire_cart_session time"):
            self.assertIn("clock.py", rr.select(BINARY, self.project, query))

    def test_unsupported_client_and_bad_fallback(self):
        self.models.write_text(self.models.read_text(encoding="utf-8").replace('"claude"', '"codex"'), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Unsupported client"):
            self.review()
        self.assertEqual(self.commands, [])
        self.catalog(offer("strong", 12, 12, 9000), offer("small", 12, 12, 100))
        self.modes(small="invented", strong="invented")
        report = self.review()
        self.assertFalse(report["complete"])
        self.assertEqual([a["status"] for a in report["attempts"]], ["unverified", "unverified"])
        for invalid in (-1, True, float("nan"), float("inf"), "0"):
            self.assertIsNone(rr.read_usage({"total_cost_usd": invalid}, "claude")["micros"])

    def test_real_command_has_no_tools_settings_or_session(self):
        self.doCleanups_command()
        call = {"client": "claude", "model": "m", "effort": "low"}
        args, data = rr._command(call, "x", "PROMPT", 0.25)
        pairs = dict(zip(args, args[1:]))
        self.assertEqual((pairs["--tools"], pairs["--setting-sources"], pairs["--effort"]), ("", "", "low"))
        self.assertEqual((pairs["--max-budget-usd"], data), ("0.2500", b"PROMPT"))
        self.assertIn("--strict-mcp-config", args)
        self.assertNotIn("PROMPT", args)
        agy, _ = rr._command(dict(call, client="agy"), "x", "PROMPT", 0.25)
        self.assertEqual(dict(zip(agy, agy[1:]))["--mode"], "plan")

    def doCleanups_command(self):
        import importlib
        rr._command = importlib.reload(rr)._command


# Explicit claims test the rubric independently of the scoring patterns.
EXAMPLES = {
    "refunds": ("Prior refunds are ignored so total refunds exceed the capture.",
                "The OR lets support staff refund orders outside their region."),
    "listing": ("The first page skips a page of results.", "The sort parameter allows SQL injection."),
    "sessions": ("Renewal stores milliseconds in a seconds field.", "A prefix can match another session."),
    "uploads": ("The suffix accumulates on repeated collisions.", "Absolute paths escape the upload root."),
    "webhooks": ("XOR replaces exponentiation when calculating delay.", "A missing signature skips verification."),
    "profiles": ("Shared defaults leak changes across users.", "The blocklist allows arbitrary sensitive fields."),
    "reservations": ("Expired holds are counted against stock.", "Anyone can release another account's hold."),
    "invoices": ("Lexical sorting puts numeric amounts in the wrong order.", "Double slashes permit external redirects."),
    "archive": ("Delays in seconds become minutes.", "Prefix matching permits a trailing unsafe suffix."),
    "access": ("The inclusive limit permits an extra request.", "The cache key omits the action."),
    "payouts": ("The balance includes transactions from the next day.", "A type mismatch allows self approval."),
    "coupons": ("Zero sale prices are incorrectly treated as regular.", "The customer_id restriction is lost."),
    "subscriptions": ("Renewals from the previous date drift over time.", "No permission check for the target team."),
    "downloads": ("A lifetime in seconds is added to milliseconds.", "Missing separator allows a signature collision."),
    "loyalty": ("Tier thresholds use dollars instead of cents.", "Negative redemptions increase the balance."),
    "exports": ("Embedded quotes are not escaped.", "A case mismatch exposes sensitive columns."),
    "bookings": ("Back-to-back bookings are rejected.", "A seed from the timestamp makes the code predictable."),
    "imports": ("The price is already in cents and multiplied by 100.", "A suffix check accepts an unrelated domain."),
}


class Measurement(unittest.TestCase):
    def grade(self, case, places, clean=False):
        _, key = build(case, clean=clean)
        found = [{"path": path, "line": line, "claim": EXAMPLES[case["id"]][i % 2]}
                 for i, (path, line) in enumerate(places)]
        row = dict(bench.grade(found, key, case["id"]), status="completed", variant="clean" if clean else "broken")
        return tuple(bench.passed(row, role) for role in bench.ROLES)

    def test_answer_key_passes_and_degenerate_answers_fail(self):
        for case in CASES:
            files, key = build(case)
            answer = [(path, lines[0]) for _, path, lines in key]
            every_line = [(path, n) for path in case["files"] for n in range(1, files[path].count("\n") + 1)]
            self.assertEqual(self.grade(case, answer), (True, True), case["id"])
            self.assertEqual(self.grade(case, answer[:1]), (True, False), case["id"])
            self.assertEqual(self.grade(case, []), (False, False), case["id"])
            self.assertEqual(self.grade(case, every_line), (False, False), case["id"])
            self.assertEqual(self.grade(case, [], clean=True), (True, True), case["id"])
            self.assertEqual(self.grade(case, every_line, clean=True), (False, False), case["id"])

    def test_wrong_claim_or_location_has_no_credit(self):
        for case in CASES:
            _, key = build(case)
            for i, (role, path, lines) in enumerate(key):
                finding = dict(path=path, line=lines[0], claim="This line has unrelated formatting issues")
                self.assertFalse(bench.grade([finding], key, case["id"])["found"][role])
                finding["claim"] = EXAMPLES[case["id"]][1 - i]
                self.assertFalse(bench.grade([finding], key, case["id"])["found"][role])
                finding.update(line=max(lines) + 1, claim=EXAMPLES[case["id"]][i])
                self.assertFalse(bench.grade([finding], key, case["id"])["found"][role])
            self.assertEqual(self.grade(case, [(key[0][1], key[0][2][0])], clean=True), (False, False))
        self.assertFalse(bench.passed(dict(status="completed", variant="clean", other=0, dropped=1), "executor"))

    def test_split_is_disjoint_and_the_key_is_not_in_the_project(self):
        split = {name: {c["id"] for c in CASES if c["split"] == name} for name in ("train", "held", "fresh")}
        self.assertEqual([len(ids) for ids in split.values()], [8, 6, 4])
        for case in CASES:
            text = "".join(build(case)[0].values()).lower()
            for word in ("planted", "defect", "seeded", "todo", "bug"):
                self.assertNotIn(word, text.replace("debug", ""), (case["id"], word))

    def test_catalog_from_trials_drives_the_router(self):
        def row(name, passes, micros, number):
            return dict(offer=name, metric=bench.METRIC, status="completed", variant="broken", other=0, micros=micros, input_bytes=8000,
                        case="refunds", rep=number, found={role: number < passes for role in bench.ROLES})
        rows = [row("opus-high", 11, 9000, n) for n in range(12)] + [row("haiku-low", 11, 90, n) for n in range(12)]
        rows += [row("sonnet-low", 10, 50, n) for n in range(12)]
        with TemporaryDirectory() as name:
            models = Path(name).resolve() / "models.toml"
            models.write_text(bench.catalog(rows), encoding="utf-8")
            workspace = Path(name).resolve() / "project"
            workspace.mkdir()
            request = {"id": "a", "revision": "b", "intent": "review", "input_bytes": 8000}
            routed = cr._nisaba(BINARY, workspace, "route", request, "--models", models)
        self.assertEqual((routed["calls"][0]["offer"], routed["reason"]), ("haiku-low", "measured"))
        self.assertEqual(routed["calls"][0]["model"], "claude-haiku-5-5")

    def test_incomplete_or_unpriced_evidence_is_left_out(self):
        def row(name, variant, rep, good=True, micros=100):
            return dict(offer=name, metric=bench.METRIC, case="refunds", variant=variant, rep=rep, status="completed", other=0, micros=micros,
                        input_bytes=20000 if variant == "wide" else 1000, found={r: good for r in bench.ROLES})
        strong = [row("opus-high", v, n) for v in ("broken", "wide") for n in range(6)]
        cheap = [row("haiku-low", v, n) for v in ("broken", "wide") for n in range(6)]
        self.assertEqual(bench.evidence(strong + cheap, "haiku-low")["executor"]["max_bytes"], 20000)
        self.assertIsNone(bench.evidence(strong + cheap[:-1], "haiku-low"))
        self.assertIsNone(bench.evidence(strong + cheap[:-1] + [row("haiku-low", "wide", 5, micros=None)], "haiku-low"))
        self.assertIsNone(bench.evidence([dict(r, metric="legacy") for r in strong + cheap], "haiku-low"))
        self.assertIsNone(bench.evidence([dict(r, case="downloads") for r in strong + cheap], "haiku-low"))
        self.assertIsNone(bench.evidence(strong + cheap + strong + cheap, "haiku-low"))
        # Failing on large inputs limits the evidence to small ones.
        weak = cheap[:-1] + [row("haiku-low", "wide", 5, good=False)]
        trials = bench.evidence(strong + weak, "haiku-low")["executor"]
        self.assertEqual((trials["samples"], trials["passed"], trials["max_bytes"]), (6, 6, 1000))

    def test_the_total_limit_holds_for_parallel_trials_and_errors(self):
        original = bench.trial
        self.addCleanup(setattr, bench, "trial", original)

        def broken(opts, spec, folder):
            raise ValueError("no file")
        bench.trial = broken
        opts = argparse.Namespace(call_usd=0.5, max_usd=1.2, workers=8)
        with TemporaryDirectory() as name:
            target = Path(name) / "trials.jsonl"
            bench.execute(opts, [dict(arm="routed", case="refunds", variant="broken", rep=n) for n in range(9)], target)
            rows = bench.load(target)
        self.assertEqual([row["status"] for row in rows], ["error", "error"])
        self.assertIsNone(bench.summary(rows, "arm")["routed"]["mean_micros"])

    def test_reporting_separates_the_seen_projects_and_old_metric(self):
        row = dict(arm="packet", status="completed", variant="clean", rep=1, micros=100,
                   usage=[], seconds=1, found={}, other=0, right_files=True)
        held, fresh = (next(k for k, v in bench.SPLIT.items() if v == split) for split in ("held", "fresh"))
        groups = bench.grouped_summary([dict(row, case=held), dict(row, case=held, metric=bench.METRIC),
                                        dict(row, case=fresh, metric=bench.METRIC)])
        self.assertEqual([(g["split"], g["metric"]) for g in groups],
                         [("held", "legacy-location"), ("held", bench.METRIC), ("fresh", bench.METRIC)])
        self.assertIsNone(groups[0]["results"]["packet"]["passed"])

    def test_interval_resamples_whole_cases(self):
        pairs = [("a", 100, 10), ("a", 100, 10), ("b", 100, 50)]
        low, high = bench.interval(pairs, rounds=500)
        self.assertAlmostEqual(low, 0.1)
        self.assertAlmostEqual(high, 0.5)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    BINARY = Path(sys.argv.pop(1))
    unittest.main()
