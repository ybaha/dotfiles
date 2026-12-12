"""The state guard: no test run may write the founder's real state dir, and the real-state
snapshot ignores only files a registered live worker owns.

Run: cd tests && timeout 120 python3 -m unittest test_state_guard -v
"""
import _isolate  # noqa: F401  (first: sets PI_LEAD_TEST and temp state dirs)
import os
import shutil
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

sys.path.insert(0, str(HERE))
sys.path.insert(0, str(LIB))
import report  # noqa: E402
import snapshot_state  # noqa: E402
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


def write_tree(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


class SnapshotSlugTests(unittest.TestCase):
    """The slug is what decides whether a live worker owns a watcher file."""

    def test_slug_of_every_watcher_file_name(self):
        cases = {
            "worktree-watchers/inbox/live-one.jsonl": "live-one",
            "worktree-watchers/verify/live-one.json": "live-one",
            "worktree-watchers/verify/live-one.log": "live-one",
            "worktree-watchers/verify/live-one.out": "live-one",
            "worktree-watchers/verify/live-one.lock": "live-one",
            "worktree-watchers/verify/live-one.running": "live-one",
            "worktree-watchers/verify/live-one.rerun": "live-one",
            "worktree-watchers/done/live-one.json": "live-one",
            "worktree-watchers/status/live-one.json": "live-one",
            "worktree-watchers/status/.live-one.4242": "live-one",
            "worktree-watchers/notified/live-one.json": "live-one",
            "worktree-watchers/watch-pid/live-one.pid": "live-one",
            "worktree-watchers/briefs/live-one.md": "live-one",
            "worktree-watchers/briefs/live-one.base.md": "live-one",
            "worktree-watchers/inbox/_rejected.jsonl": "",
            "worktree-watchers/live-one.json": "",
            "worktree-watchers/inbox/notASlug.jsonl": "",
            "worktree-watchers/inbox/live--one.jsonl": "",
            "worktree-watchers/inbox/nested/live-one.jsonl": "",
            "ledger/live-one.json": "",
        }
        for rel, expected in cases.items():
            with self.subTest(rel=rel):
                self.assertEqual(snapshot_state.slug_of(rel), expected)


class SnapshotCoverageTests(unittest.TestCase):
    def test_snapshot_covers_every_watcher_subdir_and_registration(self):
        files = {f"worktree-watchers/{sub}/live-one.json": "x\n"
                 for sub in snapshot_state.WATCHER_SUBDIRS}
        files["worktree-watchers/live-one.json"] = "{}"
        files["ledger/dotfiles.json"] = "[]"
        with tempfile.TemporaryDirectory(prefix="lead-snap-") as tmp:
            root = Path(tmp) / "state"
            write_tree(root, files)
            snap = snapshot_state.snapshot(root)
        self.assertEqual(sorted(snap), sorted(files))


# A live worker writes while the suites run: its own files may change, everything else may not.
BEFORE_TREE: dict[str, str] = {
    "ledger/dotfiles.json": "[]",
    "worktree-watchers/live-one.json": "{}",
    "worktree-watchers/inbox/live-one.jsonl": "a\n",
    "worktree-watchers/inbox/_rejected.jsonl": "a\n",
    "worktree-watchers/inbox/stray.jsonl": "a\n",
    "worktree-watchers/status/live-one.json": '{"state": "working"}',
    "worktree-watchers/verify/live-one.log": "ok\n",
    "worktree-watchers/watch-pid/live-one.pid": "1\n2\n",
    "worktree-watchers/done/old-one.json": "{}",
    "worktree-watchers/briefs/old-two.md": "gone in the second snapshot\n",
}
AFTER_TREE: dict[str, str] = {
    "ledger/dotfiles.json": "[]",
    "worktree-watchers/live-one.json": "{}",
    "worktree-watchers/inbox/live-one.jsonl": "a\nb\n",
    "worktree-watchers/inbox/_rejected.jsonl": "a\nb\n",
    "worktree-watchers/inbox/stray.jsonl": "a\nb\n",
    "worktree-watchers/status/live-one.json": '{"state": "idle"}',
    "worktree-watchers/verify/live-one.log": "ok\nmore\n",
    "worktree-watchers/done/old-one.json": '{"sha": "dead"}',
    # watch-pid/live-one.pid and briefs/old-two.md are gone; a worker spawned mid-run appears.
    "worktree-watchers/new-one.json": "{}",
    "worktree-watchers/inbox/new-one.jsonl": "a\n",
}


class SnapshotCompareTests(unittest.TestCase):
    """A quiet tree stays quiet; only the paths a change touched are reported."""

    def tree_of(self, tmp: str, tag: str, files: dict[str, str]) -> Path:
        root = Path(tmp) / tag
        write_tree(root, files)
        return root

    def snapshot_file(self, tmp: str, tag: str, root: Path) -> Path:
        snapfile = Path(tmp) / f"{tag}.snap"
        snapshot_state.write_snapshot(snapfile, root)
        return snapfile

    def parsed(self, snapfile: Path) -> dict[str, tuple[int, int]]:
        parsed = snapshot_state.read_snapshot(snapfile)
        self.assertIsNotNone(parsed, snapfile)
        return parsed or {}

    def change_into(self, root: Path, after: dict[str, str]) -> None:
        """Apply only the paths ``after`` really changes, so untouched mtimes stay untouched."""
        for path in [p for p in root.rglob("*") if p.is_file()]:
            if str(path.relative_to(root)) not in after:
                path.unlink()
        for rel, text in after.items():
            path = root / rel
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")

    def test_compare_ignores_only_registered_worker_files(self):
        with tempfile.TemporaryDirectory(prefix="lead-snap-") as tmp:
            before_root = self.tree_of(tmp, "before", BEFORE_TREE)
            after_root = Path(tmp) / "after"
            shutil.copytree(before_root, after_root)
            self.change_into(after_root, AFTER_TREE)
            old = self.parsed(self.snapshot_file(tmp, "before", before_root))
            new = self.parsed(self.snapshot_file(tmp, "after", after_root))
        self.assertEqual(snapshot_state.compare(old, new), [
            "worktree-watchers/briefs/old-two.md",
            "worktree-watchers/done/old-one.json",
            "worktree-watchers/inbox/_rejected.jsonl",
            "worktree-watchers/inbox/stray.jsonl",
            "worktree-watchers/new-one.json",
        ])

    def test_compare_of_an_untouched_tree_is_clean(self):
        with tempfile.TemporaryDirectory(prefix="lead-snap-") as tmp:
            before_root = self.tree_of(tmp, "before", BEFORE_TREE)
            after_root = Path(tmp) / "after"
            shutil.copytree(before_root, after_root)
            old = self.parsed(self.snapshot_file(tmp, "before", before_root))
            new = self.parsed(self.snapshot_file(tmp, "after", after_root))
        self.assertEqual(snapshot_state.compare(old, new), [])


class WatchPyRefusalTests(unittest.TestCase):
    """watch.py derives its root from the state file, so a real-dir state file must stop it."""

    def test_refuses_the_real_watchers_dir_before_writing(self):
        state_file = REAL_WATCHERS / f"{REAL_BAD_SLUG}.json"
        pid_file = REAL_WATCHERS / "watch-pid" / f"{REAL_BAD_SLUG}.pid"
        assert_guard_refuses(self, pid_file)
        self.assertFalse(state_file.exists(), f"{state_file} already existed before this run")
        self.assertFalse(pid_file.exists(), f"{pid_file} already existed before this run")
        env = {**os.environ, "PI_LEAD_TEST": "1", "WORKTREE_WATCHERS_DIR": str(REAL_WATCHERS)}
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "watch.py"), "--slug", REAL_BAD_SLUG,
             "--state", str(state_file)],
            env=env, text=True, capture_output=True, timeout=60, stdin=subprocess.DEVNULL,
        )
        self.assertEqual(proc.returncode, 3, proc.stderr)
        lines = [line for line in proc.stderr.strip().splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, proc.stderr)
        self.assertIn("refuse: test run (PI_LEAD_TEST=1)", lines[0])
        self.assertFalse(pid_file.exists(), f"the refusal wrote {pid_file}")
        self.assertFalse(state_file.exists(), f"the refusal wrote {state_file}")


if __name__ == "__main__":
    unittest.main()
