"""tests/run.sh must keep the isolation that makes a suite run safe.

Parsed as text, not executed: the point is that the one entry point keeps exporting the temp state
dirs and keeps the real-state snapshot before and after the suites, after any rewrite of the loops.
Comment lines are dropped first, so a commented-out step never satisfies a check.

Run: cd tests && timeout 60 python3 -m unittest test_run_sh_guard -v
"""
from __future__ import annotations

import unittest
from pathlib import Path

RUN_SH = Path(__file__).resolve().parent / "run.sh"
STATE_DIR_EXPORTS = (
    "WORKTREE_WATCHERS_DIR",
    "LEDGER_DIR",
    "LEAD_PLANS_DIR",
    "LEAD_REVIEWS_DIR",
    "LEAD_LESSONS_DIR",
)


def active_lines(text: str) -> list[str]:
    """The script's executable lines: whole-line comments dropped."""
    return [line for line in text.splitlines() if not line.lstrip().startswith("#")]


class RunShIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.lines = active_lines(RUN_SH.read_text(encoding="utf-8"))
        self.text = "\n".join(self.lines)
        self.write_before = self.index_of(
            lambda line: "snapshot_state.py" in line
            and "SNAPSHOT_BEFORE" in line and "--compare" not in line)
        self.write_after = self.index_of(
            lambda line: "snapshot_state.py" in line
            and "SNAPSHOT_AFTER" in line and "--compare" not in line)
        self.compare = self.index_of(
            lambda line: "snapshot_state.py" in line and "--compare" in line
            and "SNAPSHOT_BEFORE" in line and "SNAPSHOT_AFTER" in line)
        self.python_suites = self.index_of(
            lambda line: line.lstrip().startswith("for ") and "test_*.py" in line)

    def index_of(self, predicate) -> int:
        """Index of the first matching line, or -1."""
        for index, line in enumerate(self.lines):
            if predicate(line):
                return index
        return -1

    def test_marks_the_run_as_a_test(self):
        self.assertRegex(self.text, r"(?m)^\s*export\s+PI_LEAD_TEST=1\b")

    def test_points_every_state_dir_at_the_temp_root(self):
        self.assertRegex(self.text, r"(?m)^\s*LEAD_TEST_TMP=.*mktemp\s+-d")
        for name in STATE_DIR_EXPORTS:
            with self.subTest(export=name):
                self.assertRegex(self.text, rf"(?m)^\s*export\s+{name}=\"?\$(\{{)?LEAD_TEST_TMP\b")

    def test_snapshots_the_real_state_before_and_after_the_suites(self):
        self.assertNotEqual(self.write_before, -1, "run.sh must snapshot the real state up front")
        self.assertNotEqual(self.write_after, -1, "run.sh must snapshot the real state at the end")
        self.assertNotEqual(self.compare, -1, "run.sh must compare the two snapshots")
        self.assertLess(self.write_before, self.compare)
        self.assertLess(self.write_after, self.compare)

    def test_the_baseline_snapshot_comes_before_the_python_suites(self):
        self.assertNotEqual(self.python_suites, -1, "run.sh must still run the python suites")
        self.assertLess(self.write_before, self.python_suites)

    def test_a_missing_baseline_fails_the_run(self):
        self.assertIn("real-state untouched", self.text)
        self.assertIn("FAIL real-state untouched (no baseline snapshot)", self.text)


if __name__ == "__main__":
    unittest.main()
