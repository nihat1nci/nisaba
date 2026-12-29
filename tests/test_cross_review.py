"""Offline tests. Fake reviewers replace both CLIs. No model call or account is used.

python -I -B tests/test_cross_review.py <absolute nisaba executable>
"""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations/cross-review"))
import cross_review as cr

BINARY = None
CART = "def total(prices):\n    result = 0\n    for i in range(1, len(prices)):\n        result += prices[i]\n    return result\n"
FAKE = """import json, pathlib, sys
mode = sys.argv[1]
seen = sorted(p.relative_to('.').as_posix() for p in pathlib.Path('.').rglob('*') if p.is_file())
row = lambda line, quote, **kw: dict({'path': 'src/cart.py', 'line': line, 'severity': 'low', 'claim': mode, 'quote': quote}, **kw)
if mode == 'crash': sys.exit('account detail')
if mode == 'hang':
    import subprocess, time
    subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
    time.sleep(60)
if mode == 'env':
    import os
    print(json.dumps({'structured_output': {'findings': [row(1, 'def total(prices):', claim=' '.join(sorted({n.upper() for n in os.environ} & {'PATH', 'ACME_API_KEY', 'DB_PASSWORD', 'ANTHROPIC_API_KEY', 'GEMINI_API_KEY', 'CLAUDECODE'})))]}}))
    sys.exit()
if mode == 'edit': pathlib.Path('src/cart.py').write_text('tampered')
if mode == 'late': import time; time.sleep(1)
found = {
    'claude': [row(3, '    for i in range(1, len(prices)):'), row(90, 'return result', severity='medium'), row(1, 'invented line'), row(1, 'result')],
    'agy': [row(4, 'for i in  range(1, len(prices)):', severity='high'), row(1, 'x = 1', path='../secret.py'), {'path': 1}],
    'edit': [row(2, 'result = 0'), row(1, 'tampered')],
    'late': [row(1, pathlib.Path('src/cart.py').read_text().splitlines()[0])],
    'files': [row(1, 'def total(prices):', claim=','.join(seen))],
}[mode]
print(json.dumps({'structured_output': {'findings': found}}))
"""


class CrossReview(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix="nisaba-cross-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / "proje İş"
        self.put("src/cart.py", CART)
        self.put("src/other.py", "def other(): pass\n")
        self.fake = Path(self.temp.name) / "fake.py"
        self.fake.write_text(FAKE, encoding="utf-8")
        self.modes = {"claude": "claude", "agy": "agy"}
        original = dict(cr.REVIEWERS)
        self.addCleanup(cr.REVIEWERS.update, original)
        for name in original:
            cr.REVIEWERS[name] = lambda exe, prompt, model, name=name: (
                [exe, "-I", str(self.fake), self.modes[name]], b"")

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def review(self, paths=("src/cart.py",), names=("claude", "agy"), **options):
        request = {"task": {"id": "r-1", "revision": "r1", "intent": "review", "paths": list(paths)},
                   "objective": "Find defects"}
        return cr.cross_review(BINARY, self.root, request, {n: sys.executable for n in names},
                               **{"run": True, "timeout": 30, **options})

    def test_preview_makes_no_call_and_shows_the_prompt(self):
        self.modes = {"claude": "crash", "agy": "crash"}
        report = self.review(run=False)
        self.assertFalse(report["executed"])
        self.assertIn("src/cart.py", report["prompt"])
        self.assertEqual(report["steps"][0], "planner")
        self.assertNotIn("same_place", report)

    def test_same_place_line_correction_and_discarded_quotes(self):
        report = self.review()
        self.assertTrue(report["complete"])
        self.assertEqual([(r["line"], r["severity"], r["claim"]) for r in report["same_place"]],
                         [(3, "high", {"claude": "claude", "agy": "agy"})])
        self.assertEqual([(r["reviewer"], r["line"]) for r in report["single"]], [("claude", 5)])
        self.assertEqual(sorted((r["reviewer"], r["reason"]) for r in report["discarded"]),
                         [("agy", "malformed"), ("agy", "path_not_reviewed"), ("claude", "quote_not_found"),
                          ("claude", "quote_not_found")])
        self.assertTrue(report["copies_removed"])

    def test_only_selected_files_are_visible(self):
        self.modes["claude"] = "files"
        report = self.review(names=("claude",))
        self.assertEqual(report["single"][0]["claim"], "src/cart.py")

    def test_edits_touch_copies_only_and_do_not_become_evidence(self):
        self.modes["claude"] = "edit"
        report = self.review(names=("claude",))
        self.assertEqual((self.root / "src/cart.py").read_text(encoding="utf-8"), CART)
        self.assertEqual([r["quote"] for r in report["single"]], ["result = 0"])
        self.assertEqual(report["changed_during_review"], [])

    def test_reviewers_cannot_change_each_others_input(self):
        self.modes = {"claude": "edit", "agy": "late"}
        report = self.review()
        self.assertTrue(report["complete"])
        self.assertEqual(report["reviewers"]["agy"]["quoted"], 1)

    def test_one_failure_keeps_the_other_result_without_echoing_output(self):
        self.modes["agy"] = "crash"
        report = self.review()
        self.assertFalse(report["complete"])
        self.assertEqual(report["reviewers"]["agy"]["status"], "failed")
        self.assertEqual(report["reviewers"]["claude"]["quoted"], 2)
        self.assertNotIn("account detail", json.dumps(report))

    def test_timeout_is_reported(self):
        self.modes["claude"] = "hang"
        report = self.review(names=("claude",), timeout=2)
        self.assertEqual(report["reviewers"]["claude"]["status"], "timed_out")
        # A surviving helper would still hold its working directory on Windows.
        self.assertTrue(report["copies_removed"])
        self.assertFalse(report["complete"])

    def test_credentials_and_unsupported_files_are_never_sent(self):
        self.modes = {"claude": "files", "agy": "files"}
        self.put("src/config.js", "const api_key = 'private_marker';\n")
        self.put("data.bin", "plain")
        for path in ("src/config.js", "data.bin"):
            with self.assertRaises(ValueError) as caught:
                self.review(paths=("src/cart.py", path))
            self.assertNotIn("private_marker", str(caught.exception))
        for path in ("../outside.py", "src", "missing.py", "src/../src/cart.py"):
            with self.assertRaises(ValueError):
                self.review(paths=(path,))

    def test_workspace_exclusions_apply_to_explicit_selections(self):
        self.modes = {"claude": "files", "agy": "files"}
        self.put("src/local.py", "pass\n")
        self.put("lib/a.py", "pass\n")
        self.put("lib/b.py", "pass\n")
        self.review(paths=("src/local.py", "lib/a.py", "lib/b.py"))
        self.put(".gitignore", "local.py\n")
        self.put("lib/.nisabaignore", "a.py\n")
        self.put(".git/info/exclude", "b.py\n")
        for path in ("src/local.py", "lib/a.py", "lib/b.py"):
            with self.assertRaisesRegex(ValueError, '"ignored":1'):
                self.review(paths=(path,))
        self.put("vendored/.git/HEAD", "ref")
        self.put("vendored/x.py", "pass\n")
        with self.assertRaisesRegex(ValueError, "nested repository"):
            self.review(paths=("vendored/x.py",))

    def test_linked_and_oversized_files_are_refused(self):
        self.put(".hidden/key.py", "pass\n")
        self.put("big.py", "#" * (cr.MAX_SOURCE + 1))
        os.link(self.root / "src/other.py", self.root / "src/hard.py")
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(self.root / "docs"), str(self.root / ".hidden")],
                           check=True, capture_output=True)
        else:
            os.symlink(self.root / ".hidden", self.root / "docs")
        for path in ("docs/key.py", "src/hard.py", "big.py"):
            with self.assertRaises(ValueError):
                self.review(paths=(path,))

    def test_unrelated_credentials_stay_out_of_the_client_environment(self):
        added = {"ACME_API_KEY": "x", "DB_PASSWORD": "x", "ANTHROPIC_API_KEY": "x", "GEMINI_API_KEY": "x", "CLAUDECODE": "1"}
        before = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(before)))
        os.environ.update(added)
        self.modes["claude"] = "env"
        self.assertEqual(self.review(names=("claude",))["single"][0]["claim"], "ANTHROPIC_API_KEY PATH")
        self.modes["agy"] = "env"
        self.assertEqual(self.review(names=("agy",))["single"][0]["claim"], "GEMINI_API_KEY PATH")

    def test_malformed_requests_and_script_wrappers_are_refused(self):
        for request in (None, ["task", "objective"], {"task": 1, "objective": "x"},
                        {"task": {"intent": "review", "paths": "src/cart.py"}, "objective": "x"}):
            with self.assertRaises(ValueError):
                cr.cross_review(BINARY, self.root, request, {"claude": sys.executable})
        wrapper = Path(self.temp.name) / "agy.cmd"
        wrapper.write_text("@echo off")
        if os.name == "nt":
            with self.assertRaisesRegex(ValueError, "script wrapper"):
                cr.cross_review(BINARY, self.root, {"task": {"id": "a", "revision": "b", "intent": "review",
                                "paths": ["src/cart.py"]}, "objective": "x"}, {"agy": wrapper})

    def test_destinations_and_run_are_explicit(self):
        for flag in (1, "false", None):
            with self.assertRaises(ValueError):
                self.review(run=flag)
        with self.assertRaises(ValueError):
            self.review(names=("unknown",))
        with self.assertRaises(ValueError):
            self.review(names=("claude",), models={"agy": "unselected"})
        with self.assertRaises(ValueError):
            self.review(names=("claude",), models={"claude": "--flag"})
        selected = {"claude": sys.executable}
        approved = cr.authorize_targets(selected, True)
        selected["agy"] = sys.executable
        self.assertEqual(approved, {"claude": sys.executable})

    def test_outbound_filter_checks_content_and_objective_before_a_call(self):
        def unexpected(*args):
            self.fail("A reviewer was launched")

        self.addCleanup(setattr, cr, "_launch", cr._launch)
        cr._launch = unexpected
        for text in ("api_key = 'short'", "password: two words", 'const uri = "https://dev@host.test/x"',
                     "https://host.test/?sig=redacted", "Authorization: Bearer EXAMPLE", "a\x00b"):
            with self.assertRaisesRegex(ValueError, "withheld"):
                cr.check_outbound(text)
        self.put("src/config.js", "const api_key = 'short';\n")
        with self.assertRaisesRegex(ValueError, "withheld"):
            self.review(paths=("src/config.js",))
        request = {"task": {"id": "r1", "revision": "r1", "intent": "review", "paths": ["src/cart.py"]},
                   "objective": "Check password='short'"}
        with self.assertRaisesRegex(ValueError, "withheld"):
            cr.cross_review(BINARY, self.root, request, {"claude": sys.executable}, run=True)

    def test_route_folders_and_ordinary_mentions_survive_preview(self):
        paths = ("app/[slug]/page.tsx", "app/(shop)/page.tsx", "routes/$id.tsx")
        for path in paths:
            self.put(path, 'const token = getToken();\nconst site = "https://example.test/";\n')
        self.assertEqual(set(self.review(paths=paths, run=False)["files"]), set(paths))

    def test_real_commands_are_read_only(self):
        for build in (cr._claude, cr._agy):
            args, data = build("x", "PROMPT", "m")
            joined = " ".join(args)
            self.assertIn("plan", args)
            self.assertIn("--model m", joined)
            self.assertNotIn("dangerously", joined)
            self.assertNotIn("accept-edits", joined)
            self.assertTrue(data == b"PROMPT" or args[-1] == "PROMPT")
        self.assertIn("Read,Grep,Glob", cr._claude("x", "p", None)[0])
        self.assertIn("--sandbox", cr._agy("x", "p", None)[0])


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    BINARY = Path(sys.argv.pop(1))
    unittest.main()
