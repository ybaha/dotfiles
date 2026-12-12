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
    # like the real hc ls: no labels
    print(json.dumps({"terminals": [{k: v for k, v in info.items() if k != "labels"}] if info else []}))
elif command == "run":
    labels = dict(args[i + 1].split("=", 1) for i, arg in enumerate(args) if arg == "--label")
    info = {"address": "t5", "name": value("--name"), "cwd": value("--cwd"), "labels": labels,
            "state": "live", "status": {"app": "pi", "state": "idle"}}
    info_path.write_text(json.dumps(info))
    print(json.dumps({"address": info["address"]}))
elif command == "get":
    info = load()
    if not info:
        sys.exit(3)
    print(json.dumps(info))
elif command == "send":
    (root / "sent.txt").write_text(args[2])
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

    def test_pinned_brief_state_and_worktree_all_name_the_base_commit(self) -> None:
        result = self.spawn()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(self.base_sha, r"^[0-9a-f]{40}$")

        # The pinned file exists, carries the base commit and differs from the authored brief.
        self.assertTrue(self.pinned.is_file(), f"no pinned brief at {self.pinned}")
        pinned_text = self.pinned.read_text(encoding="utf-8")
        self.assertIn(f"base: {self.base_sha}\n", pinned_text)
        self.assertNotIn('base: ""', pinned_text)
        self.assertEqual(pinned_text, brief.pin(GOOD, self.base_sha))
        self.assertIn("Authored body line one", pinned_text)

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


if __name__ == "__main__":
    unittest.main()
