"""One worker state, one lock: bash merges and fix rounds never lose each other's update.

``fixloop.save_state`` takes ``<state>/<slug>.json.lock`` for a whole round, so every other writer
of the same file (``adopt_workers``, ``watch.sh --lead``, ``spawn.sh --respawn``) goes through
``lib.sh update_worker_state`` and takes that same lock. These tests drive the bash helper and a
fixloop-style python round at the same time: an unlocked merge shows up as a round that vanished.

Run: cd tests && timeout 300 python3 -m unittest test_state_lock -v
"""
import _isolate  # noqa: F401  (first: sets PI_LEAD_TEST and temp state dirs)

import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
LIB = SKILL / "lib"
LIB_SH = SKILL / "scripts" / "lib.sh"

sys.path.insert(0, str(LIB))
import fixloop  # noqa: E402

SLUG = "lock"

# update_worker_state is the only bash writer of the worker state: source lib.sh in a fresh shell.
BASH_UPDATE = """set -uo pipefail
source "$1" || exit 1
shift
slug="$1"
shift
update_worker_state "$slug" "$@"
"""

# One fix round the way lib/fixloop.py does it: take the lock, read, decide, write, release.
PY_ROUND = """import fcntl, json, os, sys, time
from pathlib import Path

state, slug, delay = Path(sys.argv[1]), sys.argv[2], float(sys.argv[3])
lock = state / f"{slug}.json.lock"
path = state / f"{slug}.json"
fd = os.open(lock, os.O_WRONLY | os.O_CREAT, 0o600)
try:
    fcntl.flock(fd, fcntl.LOCK_EX)
    data = json.loads(path.read_text(encoding="utf-8"))
    time.sleep(delay)  # widen the read-modify-write window the lock has to cover
    fix = dict(data.get("fix") or {})
    fix["round"] = int(fix.get("round") or 0) + 1
    data["fix"] = fix
    tmp = state / f".{slug}.json.{os.getpid()}"
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)
finally:
    os.close(fd)
"""


class StateLockCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="lead-state-lock-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.state = self.root / "worktree-watchers"
        self.state.mkdir()
        self.env = dict(
            os.environ,
            PI_LEAD_TEST="1",
            WORKTREE_WATCHERS_DIR=str(self.state),
        )
        self.round_script = self.root / "round.py"
        self.round_script.write_text(PY_ROUND, encoding="utf-8")
        self.write_state()

    # --- fixtures ---
    def state_path(self) -> Path:
        return self.state / f"{SLUG}.json"

    def lock_path(self) -> Path:
        return self.state / f"{SLUG}.json.lock"

    def write_state(self, **extra: object) -> None:
        data = {
            "slug": SLUG,
            "terminal": "t42",
            "worktreePath": str(self.root / "wt"),
            "base": "master",
            "repoRoot": str(self.root / "repo"),
            "lead": {"terminal": "t1", "cwd": str(self.root)},
            "merges": 0,
            "fix": {"round": 0, "parked": False},
        }
        data.update(extra)
        self.state_path().write_text(json.dumps(data), encoding="utf-8")

    def read_state(self) -> dict:
        return json.loads(self.state_path().read_text(encoding="utf-8"))

    def bash_update_cmd(self, filter_: str, *args: str) -> list[str]:
        return ["bash", "-c", BASH_UPDATE, "_", str(LIB_SH), SLUG, filter_, *args]

    def run_update(self, filter_: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(self.bash_update_cmd(filter_, *args), env=self.env,
                              capture_output=True, text=True, timeout=120)

    def run_round(self, delay: float) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(self.round_script), str(self.state), SLUG, str(delay)],
            env=self.env, capture_output=True, text=True, timeout=120,
        )

    # --- tests ---
    def test_one_merge_lands(self) -> None:
        done = self.run_update('.merges = ((.merges // 0) + 1)')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.read_state()["merges"], 1)
        # Untouched keys survive: a merge adds, never rewrites the whole object.
        self.assertEqual(self.read_state()["terminal"], "t42")
        self.assertTrue(self.lock_path().exists(), "the merge did not use the round lock file")

    def test_parallel_merges_keep_every_increment(self) -> None:
        procs = [subprocess.Popen(self.bash_update_cmd('.merges = ((.merges // 0) + 1)'), env=self.env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for _ in range(20)]
        for proc in procs:
            _out, err = proc.communicate(timeout=120)
            self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(self.read_state()["merges"], 20)

    def test_fix_round_and_parallel_merges_do_not_clobber(self) -> None:
        rounds = [subprocess.Popen(
            [sys.executable, str(self.round_script), str(self.state), SLUG, "0.03"],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for _ in range(10)]
        merges = [subprocess.Popen(self.bash_update_cmd('.merges = ((.merges // 0) + 1)'), env=self.env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                  for _ in range(20)]
        for proc in rounds + merges:
            _out, err = proc.communicate(timeout=120)
            self.assertEqual(proc.returncode, 0, err)
        state = self.read_state()
        self.assertEqual(state["fix"]["round"], 10, "a bash merge swallowed a fix round")
        self.assertEqual(state["merges"], 20, "a fix round swallowed a merge")

    def test_merge_waits_for_a_round_holding_the_lock(self) -> None:
        # The ordering proof: the merge must see the round's write, not read a stale copy.
        fd = os.open(self.lock_path(), os.O_WRONLY | os.O_CREAT, 0o600)
        proc = None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            proc = subprocess.Popen(self.bash_update_cmd('.merges = ((.merges // 0) + 1)'),
                                    env=self.env, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True)
            time.sleep(0.5)
            self.assertIsNone(proc.poll(), "update_worker_state ignored the round lock")
            state = self.read_state()
            state["fix"] = {"round": 1, "parked": False}
            self.state_path().write_text(json.dumps(state), encoding="utf-8")
        finally:
            os.close(fd)
        _out, err = proc.communicate(timeout=120)
        self.assertEqual(proc.returncode, 0, err)
        state = self.read_state()
        self.assertEqual(state["merges"], 1)
        self.assertEqual(state["fix"]["round"], 1, "the merge read the state before the round wrote it")

    def test_merge_from_the_lock_holder_does_not_wait_for_it_again(self) -> None:
        # fixloop.py holds the lock while it runs spawn.sh --respawn, which merges this same state:
        # the child must not queue behind its own ancestor's lock.
        fd = os.open(self.lock_path(), os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            env = dict(self.env, LEAD_STATE_LOCKED=str(self.lock_path()))
            done = subprocess.run(self.bash_update_cmd('.merges = ((.merges // 0) + 1)'), env=env,
                                  capture_output=True, text=True, timeout=30)
        finally:
            os.close(fd)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.read_state()["merges"], 1)

    def test_run_tool_hands_the_held_lock_to_the_tool(self) -> None:
        probe = [sys.executable, "-c", "import os; print(os.environ.get('LEAD_STATE_LOCKED', ''))"]
        held = fixloop.run_tool(probe, lock=self.lock_path())
        self.assertEqual(held.returncode, 0, held.stderr)
        self.assertEqual(held.stdout.strip(), str(self.lock_path()))
        free = fixloop.run_tool(probe)
        self.assertEqual(free.stdout.strip(), "", "a tool run outside the lock must not claim it")

    def test_lock_path_is_the_one_fixloop_uses(self) -> None:
        self.assertEqual(fixloop.lock_path(self.state, SLUG), self.lock_path())
        self.assertEqual(fixloop.state_path(self.state, SLUG), self.state_path())
        self.assertEqual(self.run_update('.merges = 1').returncode, 0)
        self.assertTrue(self.lock_path().exists())

    def test_missing_state_is_refused(self) -> None:
        done = subprocess.run(["bash", "-c", BASH_UPDATE, "_", str(LIB_SH), "ghost", '.merges = 1'],
                              env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 1)
        self.assertIn("state missing", done.stderr)
        self.assertFalse((self.state / "ghost.json").exists(), "a refused merge created a state file")

    def test_filter_error_leaves_the_state_alone(self) -> None:
        before = self.state_path().read_text(encoding="utf-8")
        done = self.run_update(".merges = .merges +")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.state_path().read_text(encoding="utf-8"), before)
        self.assertEqual(sorted(p.name for p in self.state.iterdir()),
                         [f"{SLUG}.json", f"{SLUG}.json.lock"], "a failed merge left a temp file")


if __name__ == "__main__":
    unittest.main()
