"""The state guard: no test run may write the founder's real state dir.

Run: cd tests && timeout 120 python3 -m unittest test_state_guard -v
"""
import _isolate  # noqa: F401  (first: sets PI_LEAD_TEST and temp state dirs)
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
LIB = SKILL / "lib"
SCRIPTS = SKILL / "scripts"

sys.path.insert(0, str(LIB))
import report  # noqa: E402
import statepath  # noqa: E402

REAL_ROOT = statepath.real_state_root()
REAL_BAD_SLUG = "guard-test-zz"
REAL_INBOX = REAL_ROOT / "worktree-watchers" / "inbox" / f"{REAL_BAD_SLUG}.jsonl"
REAL_WATCHERS = REAL_ROOT / "worktree-watchers"
REAL_LEDGER_DIR = REAL_ROOT / "ledger"
REAL_WORKER_STATE = REAL_WATCHERS / f"{REAL_BAD_SLUG}.json"


def env_without_test_flag() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k != "PI_LEAD_TEST"}


def assert_guard_refuses(case: unittest.TestCase, path: Path) -> None:
    """Fail before a real-dir subprocess: if the guard regressed, the subprocess would write it."""
    if not statepath.is_test_run():
        case.fail("PI_LEAD_TEST must be 1 for a real-dir test")
    try:
        statepath.guard_write(path)
    except statepath.StateGuardError:
        return
    case.fail(f"guard regressed: guard_write({path}) did not refuse; not running the real-dir call")


class GuardWriteTests(unittest.TestCase):
    def test_refuses_real_state_path_during_test_run(self):
        target = REAL_ROOT / "ledger" / "never-written.json"
        self.assertEqual(statepath.is_test_run(), True)
        with self.assertRaises(statepath.StateGuardError) as caught:
            statepath.guard_write(target)
        self.assertIn("refuse: test run (PI_LEAD_TEST=1)", str(caught.exception))
        self.assertIn("LEDGER_DIR", str(caught.exception))
        self.assertFalse(target.exists(), "the guard must not create the file it refuses")

    def test_refuses_the_real_root_itself(self):
        with self.assertRaises(statepath.StateGuardError):
            statepath.guard_write(REAL_ROOT)

    def test_permits_a_temp_path(self):
        with tempfile.TemporaryDirectory(prefix="lead-guard-") as tmp:
            statepath.guard_write(Path(tmp) / "ledger" / "ok.json")

    def test_permits_the_real_path_when_the_flag_is_off(self):
        target = REAL_ROOT / "ledger" / "never-written.json"
        with unittest.mock.patch.dict(os.environ, env_without_test_flag(), clear=True):
            self.assertEqual(statepath.is_test_run(), False)
            statepath.guard_write(target)  # no raise; nothing is written
        self.assertFalse(target.exists())


class EventsCliRefusalTests(unittest.TestCase):
    def test_events_emit_refuses_the_real_state_dir(self):
        assert_guard_refuses(self, REAL_INBOX)
        existed = REAL_INBOX.exists()
        env = {
            **os.environ,
            "PI_LEAD_TEST": "1",
            "WORKTREE_WATCHERS_DIR": str(REAL_ROOT / "worktree-watchers"),
        }
        proc = subprocess.run(
            [sys.executable, str(LIB / "events.py"), "emit", "--slug", REAL_BAD_SLUG,
             "--kind", "progress", "--summary", "a test must never land here"],
            env=env, text=True, capture_output=True, timeout=60,
        )
        self.assertNotEqual(proc.returncode, 0, proc.stdout)
        lines = [line for line in proc.stderr.strip().splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, proc.stderr)
        self.assertTrue(lines[0].startswith("error: refuse:"), proc.stderr)
        self.assertFalse(REAL_INBOX.exists(), f"the refusal wrote {REAL_INBOX}")
        self.assertFalse(existed, f"{REAL_INBOX} already existed before this run")


class LedgerCliRefusalTests(unittest.TestCase):
    def test_ledger_add_refuses_the_real_ledger_dir(self):
        ledger_file = REAL_LEDGER_DIR / f"{REAL_BAD_SLUG}.json"
        assert_guard_refuses(self, ledger_file)
        self.assertFalse(ledger_file.exists(), f"{ledger_file} already existed before this run")
        env = {**os.environ, "PI_LEAD_TEST": "1", "LEDGER_DIR": str(REAL_LEDGER_DIR)}
        proc = subprocess.run(
            ["bash", str(SCRIPTS / "ledger.sh"), "--project", REAL_BAD_SLUG,
             "add", "need", "a test must never land here", "--rec", "nothing"],
            env=env, text=True, capture_output=True, timeout=60,
        )
        self.assertNotEqual(proc.returncode, 0, proc.stdout)
        lines = [line for line in proc.stderr.strip().splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, proc.stderr)
        self.assertTrue(lines[0].startswith("error: refuse:"), proc.stderr)
        self.assertFalse(ledger_file.exists(), f"the refusal wrote {ledger_file}")


class ReportMarkerRefusalTests(unittest.TestCase):
    def test_write_marker_refuses_the_real_watchers_root(self):
        marker = REAL_WATCHERS / "done" / f"{REAL_BAD_SLUG}.json"
        assert_guard_refuses(self, marker)
        with self.assertRaises(statepath.StateGuardError):
            report.write_marker(REAL_WATCHERS, REAL_BAD_SLUG, {"sha": "deadbeef"})
        self.assertFalse(marker.exists(), f"the refusal wrote {marker}")


class BashGuardTests(unittest.TestCase):
    def source_and_guard(self, path: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", "-c", 'set -uo pipefail; source "$1"; shift; guard_state_write "$@"', "_",
             str(SCRIPTS / "lib.sh"), str(path)],
            env=env, text=True, capture_output=True, timeout=60,
        )

    def test_refuses_real_state_path_during_test_run(self):
        target = REAL_ROOT / "ledger" / "never-written.json"
        proc = self.source_and_guard(target, {**os.environ, "PI_LEAD_TEST": "1"})
        self.assertEqual(proc.returncode, 1, proc.stderr)
        lines = [line for line in proc.stderr.strip().splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, proc.stderr)
        self.assertTrue(lines[0].startswith("refuse: test run (PI_LEAD_TEST=1)"), proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertFalse(target.exists())

    def test_permits_a_temp_path(self):
        with tempfile.TemporaryDirectory(prefix="lead-guard-") as tmp:
            proc = self.source_and_guard(Path(tmp) / "ok.json", {**os.environ, "PI_LEAD_TEST": "1"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")

    def test_permits_the_real_path_when_the_flag_is_off(self):
        target = REAL_ROOT / "ledger" / "never-written.json"
        proc = self.source_and_guard(target, env_without_test_flag())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(target.exists())


class BashWorkerStateRefusalTests(unittest.TestCase):
    def test_write_worker_state_refuses_the_real_watchers_dir(self):
        assert_guard_refuses(self, REAL_WORKER_STATE)
        self.assertFalse(REAL_WORKER_STATE.exists(), f"{REAL_WORKER_STATE} already existed before this run")
        env = {**os.environ, "PI_LEAD_TEST": "1", "WORKTREE_WATCHERS_DIR": str(REAL_WATCHERS)}
        proc = subprocess.run(
            ["bash", "-c", 'set -uo pipefail; source "$1"; shift; write_worker_state "$@"', "_",
             str(SCRIPTS / "lib.sh"), REAL_BAD_SLUG, "tguard", "/tmp/never", "master",
             "/tmp/never", "tlead", "/tmp/never"],
            env=env, text=True, capture_output=True, timeout=60,
        )
        self.assertNotEqual(proc.returncode, 0, proc.stdout)
        lines = [line for line in proc.stderr.strip().splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, proc.stderr)
        self.assertTrue(lines[0].startswith("refuse: test run (PI_LEAD_TEST=1)"), proc.stderr)
        self.assertFalse(REAL_WORKER_STATE.exists(), f"the refusal wrote {REAL_WORKER_STATE}")


if __name__ == "__main__":
    unittest.main()
