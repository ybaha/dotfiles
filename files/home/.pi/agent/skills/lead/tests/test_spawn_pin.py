"""spawn.sh end to end (no dry-run): the pinned brief, the pinned header and the worker state.

A real `git worktree add` runs against a temp repo, and `hc`/`pi` are fakes on PATH, so no
terminal is created. `HOME` is a temp dir too: spawn.sh puts the worktree under
`$HOME/.herdr/worktrees/<repo-name>/<slug>`, and state dirs stay temp (PI_LEAD_TEST guards the real one).

Run: cd tests && timeout 300 python3 -m unittest test_spawn_pin -v
"""
import _isolate  # noqa: F401  (first: sets PI_LEAD_TEST and temp state dirs)
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
SCRIPTS = SKILL / "scripts"
LIB_SH = SCRIPTS / "lib.sh"

sys.path.insert(0, str(SKILL / "lib"))
import brief  # noqa: E402

SLUG = "pin-worker"

FAKE_HC = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
root = Path(os.environ["FAKE_HC_DIR"])
root.mkdir(parents=True, exist_ok=True)
with (root / "calls.jsonl").open("a") as handle:
    handle.write(json.dumps(args) + "\\n")
command = args[0]
info_path = root / "terminal.json"


def load():
    return json.loads(info_path.read_text()) if info_path.exists() else None


def value(flag):
    return args[args.index(flag) + 1]


if command == "ls":
    info = load()
    extra_path = root / "extra_terminals.json"
    extra = json.loads(extra_path.read_text()) if extra_path.exists() else []
    # like the real hc ls: no labels
    current = [{k: v for k, v in info.items() if k != "labels"}] if info else []
    print(json.dumps({"terminals": current + extra}))
elif command == "run":
    labels = dict(args[i + 1].split("=", 1) for i, arg in enumerate(args) if arg == "--label")
    # FAKE_HC_STARTS=0 is a worker whose Pi never begins a turn (the failed-delivery path).
    info = {"address": "t5", "name": value("--name"), "cwd": value("--cwd"), "labels": labels,
            "state": "live", "status": {"app": "pi", "state": "idle"}, "turn": 0,
            "starts": os.environ.get("FAKE_HC_STARTS") != "0"}
    info_path.write_text(json.dumps(info))
    print(json.dumps({"address": info["address"]}))
elif command == "get":
    info = load()
    if not info:
        sys.exit(3)
    print(json.dumps(info))
elif command == "send":
    rest = args[1:]
    if '--' in rest:
        rest = [item for item in rest if item != '--']
    elif len(rest) > 1 and rest[1].startswith('-'):
        print("error: unexpected argument '%s' found" % rest[1], file=sys.stderr)
        sys.exit(2)
    info = load()
    (root / "sent.txt").write_text(rest[1])
    if info is not None and info.get("starts", True):
        info["status"]["state"] = "working"
        info["turn"] = info.get("turn", 0) + 1
        info_path.write_text(json.dumps(info))
    print("{}")
elif command in ("wait", "rm", "kill"):
    print("{}")
else:
    sys.exit(99)
'''

FAKE_PI = '#!/bin/sh\nexit 0\n'

GOOD = """---
slug: pin-worker
base: ""
files: [src/**]
check: "true"
blocked_by: []
group: ""
role: impl
kind: code
---
Authored body line one
Authored body line two
"""


def make_executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o700)


class WriteWorkerStateTests(unittest.TestCase):
    """FINDING 2a: the three new state fields, with and without the new arguments."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="lead-pin-state-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.env = dict(
            os.environ,
            HOME=str(self.root / "home"),
            WORKTREE_WATCHERS_DIR=str(self.state),
            LEDGER_DIR=str(self.root / "ledger"),
            PI_LEAD_TEST="1",
        )

    def write(self, *extra: str) -> dict:
        args = [SLUG, "t5", str(self.root / "wt"), "master", str(self.root / "repo"), "t1", "/lead", "", "", ""]
        code = 'source "$1"; shift; write_worker_state "$@"'
        result = subprocess.run(
            ["bash", "-c", code, "bash", str(LIB_SH), *args, *extra],
            env=self.env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads((self.state / f"{SLUG}.json").read_text(encoding="utf-8"))

    def test_new_fields_are_null_when_the_arguments_are_omitted(self) -> None:
        data = self.write()
        self.assertIsNone(data["baseSha"])
        self.assertIsNone(data["brief"])
        self.assertIsNone(data["header"])

    def test_new_fields_are_stored_when_the_arguments_are_given(self) -> None:
        sha = "0123456789abcdef0123456789abcdef01234567"
        brief_path = str(self.state / "briefs" / f"{SLUG}.md")
        header, _ = brief.parse(GOOD)
        assert header is not None
        header_json = json.dumps(brief.to_dict(header), separators=(",", ":"))
        data = self.write(sha, brief_path, header_json)
        self.assertEqual(data["baseSha"], sha)
        self.assertEqual(data["brief"], brief_path)
        self.assertIsInstance(data["header"], dict)
        self.assertEqual(data["header"]["slug"], SLUG)
        self.assertEqual(data["header"]["files"], ["src/**"])

    def test_header_is_stored_when_the_new_arguments_before_it_are_empty(self) -> None:
        data = self.write("", "", '{"slug":"pin-worker","kind":"code"}')
        self.assertIsNone(data["baseSha"])
        self.assertIsNone(data["brief"])
        self.assertEqual(data["header"], {"slug": "pin-worker", "kind": "code"})


class CountLiveWorkersTests(unittest.TestCase):
    def test_hc_ls_failure_prints_one_note_and_reports_zero(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="lead-count-workers-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        make_executable(bin_dir / "hc", "#!/bin/sh\nexit 1\n")
        state = root / "state"
        state.mkdir()
        (state / "w1.json").write_text(
            json.dumps({"slug": "w1", "terminal": "t1", "lead": {"terminal": "t1", "cwd": str(root)}}),
            encoding="utf-8",
        )
        env = dict(
            os.environ,
            PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
            WORKTREE_WATCHERS_DIR=str(state),
            LEAD_TERMINAL="t1",
            LEAD_CWD=str(root),
            PI_LEAD_TEST="1",
        )
        result = subprocess.run(
            ["bash", "-c", 'source "$1"; count_live_workers', "bash", str(LIB_SH)],
            cwd=str(root), env=env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "0")
        self.assertEqual(
            result.stderr.strip(),
            "worker count unavailable (hc ls failed), cap not enforced",
        )


class SpawnRunTests(unittest.TestCase):
    """FINDING 2b: a real spawn.sh run that pins the brief and stores the pinned header."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="lead-pin-spawn-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        make_executable(self.bin / "hc", FAKE_HC)
        make_executable(self.bin / "pi", FAKE_PI)
        self.home = self.root / "home"
        self.state = self.root / "state"
        self.hc_dir = self.root / "hc"
        self.env = dict(
            os.environ,
            HOME=str(self.home),
            PATH=str(self.bin) + os.pathsep + os.environ["PATH"],
            FAKE_HC_DIR=str(self.hc_dir),
            WORKTREE_WATCHERS_DIR=str(self.state),
            LEDGER_DIR=str(self.root / "ledger"),
            HC_TERMINAL_ID="",
            LEAD_OC_FALLBACK="0",
            PI_LEAD_TEST="1",
            LEAD_VERIFY_AUTO="0",
        )
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-b", "master")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        (self.repo / "README").write_text("base\n", encoding="utf-8")
        self.git("add", "README")
        self.git("commit", "-m", "base")
        self.base_sha = self.git("rev-parse", "HEAD")
        (self.repo / "README").write_text("later\n", encoding="utf-8")
        self.git("commit", "-am", "later")
        self.head_sha = self.git("rev-parse", "HEAD")
        self.brief = self.root / "brief.md"
        self.brief.write_text(GOOD, encoding="utf-8")
        self.worktree = self.home / ".herdr" / "worktrees" / "dotfiles" / SLUG
        self.pinned = self.state / "briefs" / f"{SLUG}.md"
        self.sent = self.hc_dir / "sent.txt"

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.repo), *args],
            env=self.env, capture_output=True, text=True, check=True, timeout=30,
        ).stdout.strip()

    def spawn(self, *extra: str, env: dict | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(SCRIPTS / "spawn.sh"), "--slug", SLUG, "--brief", str(self.brief),
             "--repo", str(self.repo), "--repo-name", "dotfiles", "--base", self.base_sha,
             "--no-watch", *extra],
            cwd=str(self.repo), env=env or self.env, capture_output=True, text=True, timeout=120,
        )

    def respawn(self, *extra: str, env: dict | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(SCRIPTS / "spawn.sh"), "--slug", SLUG, "--brief", str(self.brief),
             "--no-watch", "--respawn", *extra],
            cwd=str(self.repo), env=env or self.env, capture_output=True, text=True, timeout=120,
        )

    def test_pinned_brief_state_and_worktree_all_name_the_base_commit(self) -> None:
        result = self.spawn()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(self.base_sha, r"^[0-9a-f]{40}$")

        # The pinned file exists, carries the base commit and differs from the authored brief.
        self.assertTrue(self.pinned.is_file(), f"no pinned brief at {self.pinned}")
        pinned_text = self.pinned.read_text(encoding="utf-8")
        self.assertIn(f"base: {self.base_sha}\n", pinned_text)
        self.assertNotIn('base: ""', pinned_text)
        self.assertEqual(
            pinned_text,
            brief.pin(GOOD, self.base_sha, worktree=str(self.worktree), main=str(self.repo),
                      branch=f"worktree/{SLUG}"),
        )
        self.assertIn("Authored body line one", pinned_text)
        self.assertEqual(pinned_text.count(brief.WHERE_MARKER), 1)
        self.assertIn(f"Your worktree: `{self.worktree}`", pinned_text)
        self.assertIn(f"The main checkout `{self.repo}` is read-only", pinned_text)

        # The worker is sent the pinned text, not the authored file (`$(<file)` drops trailing newlines).
        self.assertTrue(self.sent.is_file(), "hc send was never called")
        sent_text = self.sent.read_text(encoding="utf-8")
        self.assertEqual(sent_text, pinned_text.rstrip("\n"))
        self.assertIn(f"base: {self.base_sha}", sent_text)

        # State: baseSha, brief and a header whose base is the same sha.
        data = json.loads((self.state / f"{SLUG}.json").read_text(encoding="utf-8"))
        self.assertEqual(data["baseSha"], self.base_sha)
        self.assertEqual(data["brief"], str(self.pinned))
        self.assertEqual(data["header"]["base"], self.base_sha)
        self.assertEqual(data["header"]["slug"], SLUG)
        self.assertEqual(data["header"]["files"], ["src/**"])
        self.assertEqual(data["header"]["kind"], "code")
        self.assertEqual(data["terminal"], "t5")

        # The worktree was created at the base commit, on the worker branch.
        head = subprocess.run(
            ["git", "-C", str(self.worktree), "rev-parse", "HEAD"],
            env=self.env, capture_output=True, text=True, check=True, timeout=30,
        ).stdout.strip()
        self.assertEqual(head, self.base_sha)
        self.assertNotEqual(head, self.head_sha)
        branch = subprocess.run(
            ["git", "-C", str(self.worktree), "rev-parse", "--abbrev-ref", "HEAD"],
            env=self.env, capture_output=True, text=True, check=True, timeout=30,
        ).stdout.strip()
        self.assertEqual(branch, f"worktree/{SLUG}")

        # Delivery is proved by the worker starting a turn, and the run says so on its last line.
        self.assertEqual(result.stdout.splitlines()[-1], "started=yes")
        self.assertNotIn("ERROR:", result.stdout)

    def test_a_worker_that_never_starts_fails_with_the_fix_as_the_last_line(self):
        env = dict(self.env, FAKE_HC_STARTS="0", LEAD_SPAWN_START_TIMEOUT="1")
        result = self.spawn(env=env)
        self.assertEqual(result.returncode, 1, result.stdout)
        lines = result.stdout.splitlines()
        # The normal report still comes out, so a lead can see where the worker now lives.
        for prefix in ("slug=", "branch=", "path=", "terminal=", "workspace=", "model="):
            self.assertTrue(any(line.startswith(prefix) for line in lines), (prefix, lines))
        self.assertNotIn("started=yes", result.stdout)
        error = lines[-1]
        self.assertEqual(
            error,
            f"ERROR: {SLUG} did not receive its brief (no turn started within 1 s);"
            f" run: tell.sh {SLUG} --file {self.pinned}",
        )
        # And the fix really reaches the same pinned brief through tell.sh.
        self.assertTrue(self.sent.is_file(), "the brief was never sent at all")
        self.assertEqual(self.sent.read_text(encoding="utf-8"), self.pinned.read_text(encoding="utf-8").rstrip("\n"))

    def test_the_main_checkout_baseline_is_recorded_at_spawn(self) -> None:
        """What main already carried is not this worker's leak; verify ignores exactly these paths."""
        (self.repo / "wip.py").write_text("lead work in progress\n")
        (self.repo / "src").mkdir()
        (self.repo / "src" / "untracked.py").write_text("x\n")  # collapsed to src/ without -uall
        result = self.spawn()
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads((self.state / f"{SLUG}.json").read_text(encoding="utf-8"))
        self.assertEqual(data["mainDirtyAtSpawn"], ["src/untracked.py", "wip.py"])

    def test_a_respawn_keeps_the_original_baseline(self) -> None:
        baseline = ["wip.py"]
        result = self.spawn()
        self.assertEqual(result.returncode, 0, result.stderr)
        state_path = self.state / f"{SLUG}.json"
        data = json.loads(state_path.read_text(encoding="utf-8"))
        data["mainDirtyAtSpawn"] = baseline
        state_path.write_text(json.dumps(data), encoding="utf-8")
        (self.repo / "wip.py").write_text("more\n")
        again = self.respawn()
        self.assertEqual(again.returncode, 0, again.stderr)
        data = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(data["mainDirtyAtSpawn"], baseline)

    def test_a_failed_worktree_add_leaves_no_orphan_brief(self) -> None:
        # A regular file where the worktree's parent dir belongs makes `git worktree add` fail,
        # after the state guard and before any brief is written.
        blocked = self.home / ".herdr" / "worktrees" / "dotfiles"
        blocked.parent.mkdir(parents=True)
        blocked.write_text("not a directory\n", encoding="utf-8")
        result = self.spawn()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.pinned.exists(), f"orphan pinned brief left at {self.pinned}")
        self.assertFalse(self.sent.exists(), "the brief was sent although no worktree exists")
        self.assertFalse((self.state / f"{SLUG}.json").exists(), "state written without a worktree")

    def write_other_worker(self, slug: str, addr: str, *, lead: str = "t1", state: str = "live",
                           lead_cwd: str | None = None) -> None:
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / f"{slug}.json").write_text(json.dumps({
            "slug": slug, "terminal": addr, "worktreePath": str(self.root / f"wt-{slug}"),
            "repoRoot": str(self.repo), "base": "master",
            "lead": {"terminal": lead, "cwd": lead_cwd or str(self.repo)},
        }), encoding="utf-8")
        extra_path = self.hc_dir / "extra_terminals.json"
        self.hc_dir.mkdir(parents=True, exist_ok=True)
        extra = json.loads(extra_path.read_text()) if extra_path.exists() else []
        extra.append({"address": addr, "name": slug, "state": state})
        extra_path.write_text(json.dumps(extra), encoding="utf-8")

    def test_concurrency_cap_refuses_then_allow_over_cap_spawns(self) -> None:
        self.write_other_worker("w1", "t11")
        self.write_other_worker("w2", "t12")
        env = dict(self.env, HC_TERMINAL_ID="t1", LEAD_MAX_WORKERS="2")
        refused = self.spawn(env=env)
        self.assertEqual(refused.returncode, 1)
        self.assertEqual(
            refused.stderr.strip(),
            f"refuse: 2 live workers for this lead (cap 2, LEAD_MAX_WORKERS); pass --allow-over-cap to spawn {SLUG}",
        )
        self.assertEqual(len(refused.stderr.strip().splitlines()), 1)
        self.assertFalse(self.worktree.exists())
        self.assertFalse(self.pinned.exists())
        allowed = self.spawn("--allow-over-cap", env=env)
        self.assertEqual(allowed.returncode, 0, allowed.stderr)

    def test_concurrency_cap_ignores_finished_and_other_leads_workers(self) -> None:
        self.write_other_worker("dead", "t11", state="finished")
        self.write_other_worker("foreign", "t12", lead="t9", lead_cwd=str(self.root / "other"))
        env = dict(self.env, HC_TERMINAL_ID="t1", LEAD_MAX_WORKERS="1")
        result = self.spawn(env=env)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
