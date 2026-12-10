import unittest
import contextlib
import io
from pathlib import Path
from unittest.mock import patch

from scripts import capture_chats


class FakeCapture:
    def __init__(self):
        self.calls = []

    def sweep(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "initialized": False,
            "would_initialize": False,
            "captured": [],
            "eligible": [],
        }


class CombinedCaptureTests(unittest.TestCase):
    def test_runner_applies_same_thresholds_to_both_sources(self):
        first = FakeCapture()
        second = FakeCapture()
        original = capture_chats.CAPTURES
        capture_chats.CAPTURES = (("First", first), ("Second", second))
        try:
            results = capture_chats.run(dry_run=True, settle_hours=4, min_turns=3)
        finally:
            capture_chats.CAPTURES = original

        expected = {"dry_run": True, "settle_hours": 4, "min_turns": 3}
        self.assertEqual([expected], first.calls)
        self.assertEqual([expected], second.calls)
        self.assertEqual({"First", "Second"}, set(results))

    def test_registered_captures_include_all_three_sources(self):
        labels = [label for label, _ in capture_chats.CAPTURES]
        self.assertIn("Claude Code", labels)
        self.assertIn("Codex", labels)
        self.assertIn("Antigravity", labels)

    def test_combined_cli_reports_partial_failure_and_exits_nonzero(self):
        good = {"initialized": False, "would_initialize": False, "captured": [], "eligible": []}
        bad = dict(good, errors=[{"path": Path("synthetic.jsonl"), "reason": "streams differ"}])
        output = io.StringIO()
        with patch.object(capture_chats, "run", return_value={"Codex": bad, "Other": good}), patch("sys.argv", ["capture_chats.py"]), contextlib.redirect_stdout(output):
            with self.assertRaises(SystemExit) as exc:
                capture_chats.main()
        self.assertEqual(1, exc.exception.code)
        self.assertIn("Codex: SKIPPED synthetic.jsonl: streams differ", output.getvalue())
        self.assertIn("Other: 0 new chat(s) saved", output.getvalue())

    def test_combined_cli_succeeds_without_errors(self):
        result = {"initialized": False, "would_initialize": False, "captured": [], "eligible": []}
        with patch.object(capture_chats, "run", return_value={"Codex": result}), patch("sys.argv", ["capture_chats.py"]), contextlib.redirect_stdout(io.StringIO()):
            capture_chats.main()

    def test_combined_cli_reports_internal_exclusions_without_failing(self):
        result = {"initialized": False, "would_initialize": False, "captured": [],
                  "eligible": [], "errors": [], "excluded_internal_threads": 2}
        output = io.StringIO()
        with patch.object(capture_chats, "run", return_value={"Codex": result}), patch("sys.argv", ["capture_chats.py"]), contextlib.redirect_stdout(output):
            capture_chats.main()
        self.assertIn("Codex: 2 internal child thread(s) excluded", output.getvalue())


if __name__ == "__main__":
    unittest.main()
