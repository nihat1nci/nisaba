"""Offline checks. Run python -I -B tests/test_format_edits.py <absolute toolchain rustfmt>."""
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations/codex"))
from format_edits import format_edits

RUSTFMT = None


class FormatEditsTests(unittest.TestCase):
    def test_no_path_lookup(self):
        with self.assertRaises(ValueError):
            format_edits({"test.rs": ""}, rustfmt="rustfmt")

    def test_only_source_goes_to_child(self):
        edits = {"model-path.rs": "fn a(){}\n", "other.txt": "unchanged"}
        with patch("subprocess.run") as child:
            child.return_value.stdout = b"fn a() {}\n"
            result = format_edits(edits, rustfmt=sys.executable)
        child.assert_called_once()
        (args,), opts = child.call_args
        self.assertNotIn("model-path.rs", str(args))
        self.assertIn("skip_children=true", str(args))
        self.assertEqual(opts["input"], b"fn a(){}\n")
        self.assertEqual(opts["env"], {})
        self.assertFalse(Path(opts["cwd"]).exists())
        self.assertEqual(result, {"model-path.rs": "fn a() {}\n", "other.txt": "unchanged"})

    def test_timeout_and_empty_output_leave_input_unchanged(self):
        edits = {"a.rs": "fn a(){}", "b.rs": "fn b(){}"}
        original = edits.copy()
        ok = subprocess.CompletedProcess([], 0, b"fn a() {}\n")
        for failure in [subprocess.TimeoutExpired([], 10), subprocess.CompletedProcess([], 0, b"")]:
            with patch("subprocess.run", side_effect=[ok, failure]), self.assertRaises(ValueError):
                format_edits(edits, rustfmt=sys.executable)
            self.assertEqual(edits, original)

    def test_real_formatting(self):
        if not RUSTFMT:
            self.skipTest("Pass the absolute toolchain rustfmt executable")
        source = 'mod missing;\nasync fn run(){let _="ışık";}\n'
        edits = {"a.rs": source, "b.rs": source.replace("\n", "\r\n")}
        expected = 'mod missing;\nasync fn run() {\n    let _ = "ışık";\n}\n'
        result = format_edits(edits, rustfmt=RUSTFMT)
        self.assertEqual(result["a.rs"], expected)
        self.assertEqual(result["b.rs"], expected.replace("\n", "\r\n"))
        self.assertEqual(format_edits(result, rustfmt=RUSTFMT), result)
        with self.assertRaisesRegex(ValueError, "^Could not format Rust edits$"):
            format_edits({"a.rs": "fn broken("}, rustfmt=RUSTFMT)


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        RUSTFMT = sys.argv.pop(1)
    unittest.main()
