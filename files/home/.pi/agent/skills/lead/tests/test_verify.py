"""verify.py / verify.sh: the checks that make a worker's "done" trustworthy, and the report hook."""

import _isolate  # noqa: F401  (first: it points every state dir at one temp dir)

import dataclasses
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
LIB = SKILL / "lib"
SCRIPTS = SKILL / "scripts"
SCHEMAS = SKILL / "schemas"

sys.path.insert(0, str(LIB))
import brief  # noqa: E402
import events  # noqa: E402
import report  # noqa: E402
import verify  # noqa: E402

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
PINNED = object()  # write_state sentinel: "use the repo's base commit as baseSha"


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run([*GIT, "-C", str(cwd), *args], capture_output=True, text=True, check=True, timeout=60)
    return done.stdout.strip()


class VerifyCase(unittest.TestCase):
    """A temp repo with one commit, a temp state dir and one worker state file for slug 'api'."""

    slug = "api"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / "state"
        self.root.mkdir()
        self.wt = base / "wt"
        subprocess.run([*GIT, "init", "-q", "-b", "master", str(self.wt)], check=True, timeout=60)
        (self.wt / "src").mkdir()
        (self.wt / "src" / "a.py").write_text("a = 1\n")
        (self.wt / ".changelog").mkdir()
        (self.wt / ".changelog" / "keep").write_text("k\n")
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-q", "-m", "c0")
        self.base_sha = git(self.wt, "rev-parse", "HEAD")
        git(self.wt, "checkout", "-q", "-b", "work")  # a worker branch, so master is behind HEAD
        self.env = dict(os.environ, WORKTREE_WATCHERS_DIR=str(self.root), LEAD_VERIFY_AUTO="0")

    def commit(self, path: str, text: str = "x\n") -> str:
        target = self.wt / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-q", "-m", f"touch {path}")
        return git(self.wt, "rev-parse", "HEAD")

    def write_state(self, *, header: bool = True, kind: str = "code", files: tuple[str, ...] = ("src/**",),
                    check: str = "true", base_sha: object = PINNED) -> None:
        header_obj = None
        if header:
            header_obj = {
                "slug": self.slug, "base": self.base_sha, "files": list(files), "check": check,
                "blocked_by": [], "group": "", "role": "impl", "kind": kind,
            }
        pinned = self.base_sha if base_sha is PINNED else base_sha
        (self.root / f"{self.slug}.json").write_text(json.dumps({
            "slug": self.slug, "terminal": "t9", "worktreePath": str(self.wt), "base": "master",
            "repoRoot": str(self.wt), "lead": {"terminal": "t1", "cwd": str(self.wt)},
            "group": None, "next": False, "baseSha": pinned, "brief": None, "header": header_obj,
        }))

    def verify(self, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
        return subprocess.run([str(SCRIPTS / "verify.sh"), self.slug, *args], env=self.env,
                              capture_output=True, text=True, timeout=timeout)

    def result(self) -> dict:
        return json.loads((self.root / "verify" / f"{self.slug}.json").read_text())

    def inbox(self) -> list[dict]:
        return events.read_inbox(self.root, self.slug)


class OkTests(VerifyCase):
    def test_committed_change_inside_files_passes(self):
        head = self.commit("src/a.py", "a = 2\n")
        self.write_state()
        out = self.verify()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertRegex(out.stdout, r"^verified: api \(1 ahead of [0-9a-f]{7}, check [\d.]+s\)\n$")
        data = self.result()
        self.assertEqual((data["ok"], data["kind"], data["ahead"], data["dirty"], data["limited"]),
                         (True, "code", 1, 0, False))
        self.assertEqual(data["head"], head)
        self.assertEqual(data["base"], self.base_sha)
        self.assertEqual((data["check"]["rc"], data["check"]["timed_out"]), (0, False))
        self.assertEqual(data["reasons"], [])
        self.assertFalse((self.root / "verify" / "api.running").exists())
        [event] = self.inbox()
        self.assertEqual((event["kind"], event["source"]), ("progress", "watcher"))
        self.assertRegex(event["summary"], r"^verify: ok \(1 commits, check [\d.]+s\)$")

    def test_herdr_labels_and_the_changelog_file_are_not_dirt(self):
        self.commit("src/a.py")
        (self.wt / ".herdr-space").write_text("label\n")
        (self.wt / ".changelog" / "pending.md").write_text("generated\n")
        self.write_state()
        out = self.verify()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.result()["dirty"], 0)

    def test_pinned_base_is_used_and_the_merge_base_is_the_fallback(self):
        self.commit("src/a.py")
        self.write_state()
        self.assertEqual(self.verify().returncode, 0)
        self.assertEqual(self.result()["base"], self.base_sha)
        self.write_state(base_sha=None)
        self.assertEqual(self.verify().returncode, 0)
        self.assertEqual(self.result()["base"], self.base_sha)


class FailureTests(VerifyCase):
    def test_no_commits_ahead_fails(self):
        self.write_state()
        out = self.verify()
        self.assertEqual((out.returncode, out.stderr), (1, ""))
        reason = f"no commits ahead of base {self.base_sha[:7]}; commit your work"
        self.assertEqual(out.stdout, f"verify failed: api: {reason}\n")
        data = self.result()
        self.assertEqual((data["ok"], data["ahead"]), (False, 0))
        self.assertEqual(data["reasons"], [reason])
        [event] = self.inbox()
        self.assertEqual((event["kind"], event["summary"]), ("failed", f"verify: {reason}"))

    def test_dirty_worktree_fails(self):
        self.commit("src/a.py")
        (self.wt / "src" / "b.py").write_text("b = 2\n")
        self.write_state()
        out = self.verify()
        self.assertEqual(out.returncode, 1)
        data = self.result()
        self.assertEqual(data["dirty"], 1)
        self.assertEqual(data["reasons"], ["1 uncommitted files (e.g. src/b.py); commit or remove them"])

    def test_file_outside_the_briefs_files_fails(self):
        self.commit("other/x.txt")
        self.write_state()
        out = self.verify()
        self.assertEqual(out.returncode, 1)
        data = self.result()
        self.assertEqual(data["outside"], ["other/x.txt"])
        self.assertEqual(data["reasons"], ["1 files outside the brief's files (e.g. other/x.txt)"])
        self.assertEqual(data["check"]["rc"], 0)

    def test_long_outside_paths_keep_the_reason_within_the_limit(self):
        self.commit("other/" + "deep/" * 40 + "f.py")
        self.write_state()
        self.assertEqual(self.verify().returncode, 1)
        reason = self.result()["reasons"][0]
        self.assertLessEqual(len(reason), verify.REASON_MAX)
        self.assertTrue(reason.startswith("1 files outside the brief's files (e.g. other/deep/"), reason)

    def test_check_failure_records_the_rc_and_keeps_the_log(self):
        self.commit("src/a.py")
        self.write_state(check="echo boom >&2; exit 3")
        out = self.verify()
        self.assertEqual(out.returncode, 1)
        data = self.result()
        self.assertEqual((data["check"]["rc"], data["check"]["timed_out"]), (3, False))
        self.assertEqual(data["reasons"], ["check failed (rc 3): boom"])
        self.assertIn("boom", (self.root / "verify" / "api.log").read_text())

    def test_check_timeout_kills_the_run(self):
        self.commit("src/a.py")
        self.write_state(check="sleep 30")
        started = time.monotonic()
        out = self.verify("--timeout", "1")
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(out.returncode, 1)
        data = self.result()
        self.assertEqual((data["check"]["rc"], data["check"]["timed_out"]), (None, True))
        self.assertEqual(data["reasons"], ["check timed out after 1 s"])

    def set_main_checkout(self, files: tuple[str, ...], *, header: bool = True) -> Path:
        """A second checkout recorded as the state's repoRoot, with dirty files named by ``files``.

        Every parent directory holds one tracked ``.keep``, so git reports each untracked file
        instead of collapsing a wholly untracked directory into ``src/``.
        """
        main = Path(self.tmp.name) / "main"
        main.mkdir(exist_ok=True)
        if not (main / ".git").exists():
            subprocess.run([*GIT, "init", "-q", "-b", "master", str(main)], check=True, timeout=60)
            (main / "README").write_text("base\n")
            for path in files:
                parent = (main / path).parent
                parent.mkdir(parents=True, exist_ok=True)
                (parent / ".keep").write_text("k\n")
            git(main, "add", "-A")
            git(main, "commit", "-q", "-m", "base")
        for path in files:
            (main / path).parent.mkdir(parents=True, exist_ok=True)
            (main / path).write_text("leaked\n")
        self.write_state(header=header)
        state = json.loads((self.root / f"{self.slug}.json").read_text())
        state["repoRoot"] = str(main)
        (self.root / f"{self.slug}.json").write_text(json.dumps(state))
        return main

    def test_files_written_into_the_main_checkout_fail(self):
        # The 2026-12-14 incident: a worker followed an absolute path out of its brief and wrote
        # the live checkout. Its own worktree was committed and clean, so nothing else noticed.
        self.commit("src/a.py")
        self.set_main_checkout(("src/leaked.py", "src/also.py", "src/third.py",
                                "src/fourth.py", "src/fifth.py", "src/sixth.py"))
        out = self.verify()
        self.assertEqual(out.returncode, 1)
        reason = self.result()["reasons"][0]
        self.assertTrue(reason.startswith("wrote into the main checkout instead of its worktree: src/also.py"),
                        reason)
        # Never more than five paths, however many leaked (status order is alphabetical).
        self.assertEqual(reason.count("src/"), 5)
        self.assertNotIn("third", reason)

    def test_unrelated_dirt_in_the_main_checkout_does_not_fail(self):
        self.commit("src/a.py")
        self.set_main_checkout(("docs/notes.md",))
        out = self.verify()
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertEqual(self.result()["reasons"], [])

    def test_a_main_checkout_with_only_herdr_labels_does_not_fail(self):
        self.commit("src/a.py")
        main = self.set_main_checkout((".herdr-space", ".changelog/pending.md"))
        self.assertTrue(main.is_dir())
        out = self.verify()
        self.assertEqual(out.returncode, 0, out.stdout)

    def set_baseline(self, main: Path, paths: tuple[str, ...]) -> None:
        """Record what the main checkout already carried when the worker was spawned."""
        state = json.loads((self.root / f"{self.slug}.json").read_text())
        state["mainDirtyAtSpawn"] = [str(main / path) for path in ()] or list(paths)
        (self.root / f"{self.slug}.json").write_text(json.dumps(state))

    def test_paths_the_main_checkout_already_carried_at_spawn_are_not_the_workers_leak(self):
        # The lead's own work in progress (or another worker's leftovers) matches these globs;
        # only the path this worker dirtied may be reported.
        self.commit("src/a.py")
        main = self.set_main_checkout(("src/lead-wip.py", "src/leaked.py"))
        self.set_baseline(main, ("src/lead-wip.py",))
        out = self.verify()
        self.assertEqual(out.returncode, 1)
        self.assertEqual(self.result()["reasons"],
                         ["wrote into the main checkout instead of its worktree: src/leaked.py"])

    def test_a_baseline_drops_by_itself_not_the_whole_check(self):
        self.commit("src/a.py")
        main = self.set_main_checkout(("src/lead-wip.py",))
        self.set_baseline(main, ("src/lead-wip.py",))
        out = self.verify()
        self.assertEqual(out.returncode, 0, out.stdout)

    def test_a_state_without_a_baseline_treats_every_path_as_new(self):
        # Workers spawned before mainDirtyAtSpawn existed: missing key, empty set.
        self.commit("src/a.py")
        main = self.set_main_checkout(("src/leaked.py",))
        self.assertTrue(main.is_dir())
        out = self.verify()
        self.assertEqual(out.returncode, 1)
        self.assertIn("src/leaked.py", self.result()["reasons"][0])

    def test_an_untracked_directory_is_expanded_so_a_glob_matches_inside_it(self):
        # git status collapses a wholly untracked directory to "src/x/"; -uall names its files.
        self.commit("src/x/ok.py")
        main = Path(self.tmp.name) / "main"
        main.mkdir(exist_ok=True)
        subprocess.run([*GIT, "init", "-q", "-b", "master", str(main)], check=True, timeout=60)
        (main / "README").write_text("base\n")
        (main / "src").mkdir()
        (main / "src" / ".keep").write_text("k\n")
        git(main, "add", "-A")
        git(main, "commit", "-q", "-m", "base")
        (main / "src" / "x").mkdir()
        (main / "src" / "x" / "a.py").write_text("leaked\n")
        self.write_state(files=("src/x/*.py",))
        state = json.loads((self.root / f"{self.slug}.json").read_text())
        state["repoRoot"] = str(main)
        (self.root / f"{self.slug}.json").write_text(json.dumps(state))
        out = self.verify()
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertEqual(self.result()["reasons"],
                         ["wrote into the main checkout instead of its worktree: src/x/a.py"])

    def test_a_brief_without_files_skips_the_main_checkout_check(self):
        self.commit("src/a.py")
        main = self.set_main_checkout(("src/leaked.py",))
        self.assertTrue(main.is_dir())
        self.write_state(files=())
        state = json.loads((self.root / f"{self.slug}.json").read_text())
        state["repoRoot"] = str(main)
        (self.root / f"{self.slug}.json").write_text(json.dumps(state))
        self.verify()
        self.assertFalse(any("main checkout" in reason for reason in self.result()["reasons"]),
                         self.result()["reasons"])


class GitLockTests(VerifyCase):
    """The verifier must not take index.lock while a lead commits or merges next door."""

    def test_every_git_call_runs_with_optional_locks_off(self):
        calls = []
        real = subprocess.run

        def spy(*args, **kwargs):
            calls.append((args, kwargs))
            return real(*args, **kwargs)

        with mock.patch.object(verify.subprocess, "run", spy):
            verify.dirty_paths(self.wt)
            verify.changed_paths(self.wt, self.base_sha)
            verify._git(self.wt, "rev-parse", "HEAD")
        self.assertTrue(calls)
        for args, kwargs in calls:
            self.assertEqual(kwargs.get("env", {}).get("GIT_OPTIONAL_LOCKS"), "0", args)
        self.assertEqual(verify.GIT_ENV["GIT_OPTIONAL_LOCKS"], "0")


class KindTests(VerifyCase):
    """Commits and the check are owed by ``code`` alone; research and review may skip both."""

    def test_research_without_commits_or_check_passes(self):
        self.write_state(kind="research", check="")
        out = self.verify()
        self.assertEqual(out.returncode, 0, out.stderr)
        data = self.result()
        self.assertEqual((data["ok"], data["kind"], data["ahead"], data["check"]), (True, "research", 0, None))
        self.assertEqual(self.inbox()[0]["summary"], "verify: ok (0 commits, no check)")

    def test_research_may_commit(self):
        self.commit("src/a.py")
        self.write_state(kind="research", check="")
        out = self.verify()
        self.assertEqual(out.returncode, 0, out.stderr)
        data = self.result()
        self.assertEqual((data["ok"], data["kind"], data["ahead"], data["check"]), (True, "research", 1, None))
        self.assertEqual(self.inbox()[0]["summary"], "verify: ok (1 commits, no check)")

    def test_review_without_commits_or_check_passes(self):
        self.write_state(kind="review", check="")
        out = self.verify()
        self.assertEqual(out.returncode, 0, out.stderr)
        data = self.result()
        self.assertEqual((data["ok"], data["kind"], data["ahead"], data["check"]), (True, "review", 0, None))
        self.assertEqual(self.inbox()[0]["summary"], "verify: ok (0 commits, no check)")

    def test_review_may_commit_and_its_check_still_runs(self):
        self.commit("src/a.py")
        self.write_state(kind="review", check="")
        self.assertEqual(self.verify().returncode, 0)
        self.write_state(kind="review", check="exit 3")
        out = self.verify()
        self.assertEqual(out.returncode, 1)
        data = self.result()
        self.assertEqual((data["kind"], data["check"]["rc"]), ("review", 3))
        self.assertEqual(data["reasons"], ["check failed (rc 3): no output"])


class LimitedTests(VerifyCase):
    """A worker spawned before brief headers existed: never verified, never a false failure."""

    def test_no_header_skips_the_gates_and_is_unverified(self):
        self.commit("anywhere/x.txt")  # one commit, outside the brief's files: both gates would fail
        self.write_state(header=False)
        out = self.verify()
        self.assertEqual((out.returncode, out.stderr, out.stdout), (0, "", "unverified: api (no brief header)\n"))
        data = self.result()
        self.assertEqual((data["ok"], data["limited"], data["kind"], data["ahead"]), (False, True, "code", 1))
        self.assertEqual((data["outside"], data["check"]), ([], None))
        self.assertEqual(data["reasons"], ["no brief header: not verified"])
        [event] = self.inbox()
        self.assertEqual((event["kind"], event["source"]), ("progress", "watcher"))
        self.assertEqual(event["summary"], "verify: skipped (no brief header)")

    def test_no_header_without_commits_is_unverified_too(self):
        self.write_state(header=False)
        out = self.verify()
        self.assertEqual((out.returncode, out.stdout), (0, "unverified: api (no brief header)\n"))
        self.assertEqual(self.result()["reasons"], ["no brief header: not verified"])

    def test_no_header_records_dirty_paths_without_failing(self):
        (self.wt / "src" / "b.py").write_text("b = 2\n")
        self.write_state(header=False)
        out = self.verify()
        self.assertEqual(out.returncode, 0, out.stderr)
        data = self.result()
        self.assertEqual((data["ok"], data["dirty"]), (False, 1))
        self.assertEqual(data["reasons"], ["no brief header: not verified"])
        self.assertEqual([event["kind"] for event in self.inbox()], ["progress"])

    def test_no_header_writes_no_failed_event(self):
        self.commit("src/a.py")
        self.write_state(header=False)
        self.assertEqual(self.verify().returncode, 0)
        self.assertEqual([event["kind"] for event in self.inbox()], ["progress"])

    def test_status_calls_a_no_header_result_unverified(self):
        head = self.commit("src/a.py")
        self.write_state(header=False)
        self.assertEqual(self.verify().returncode, 0)
        self.assertEqual(verify.status(self.root, self.slug, head), "unverified")
        self.assertEqual(verify.status(self.root, self.slug), "unverified")
        self.assertEqual(verify.status(self.root, self.slug, "0" * 40), "stale")


class StatusTests(VerifyCase):
    def test_none_running_verified_stale_failed(self):
        self.assertEqual(verify.status(self.root, self.slug), "none")
        running = self.root / "verify" / f"{self.slug}.running"
        running.parent.mkdir(parents=True)
        running.write_text(f"{os.getpid()}\n")
        self.assertEqual(verify.status(self.root, self.slug), "running")
        dead = subprocess.Popen(["true"])
        dead.wait()
        running.write_text(f"{dead.pid}\n")
        self.assertEqual(verify.status(self.root, self.slug), "none")
        self.commit("src/a.py")
        self.write_state()
        self.assertEqual(self.verify().returncode, 0)
        head = git(self.wt, "rev-parse", "HEAD")
        self.assertEqual(verify.status(self.root, self.slug, head), "verified")
        self.assertEqual(verify.status(self.root, self.slug, "0" * 40), "stale")
        self.write_state(check="exit 3")
        self.assertEqual(self.verify().returncode, 1)
        self.assertEqual(verify.status(self.root, self.slug, head), "failed")

    def test_load_result_reads_the_json(self):
        self.commit("src/a.py")
        self.write_state()
        self.assertEqual(self.verify().returncode, 0)
        result = verify.load_result(self.root, self.slug)
        assert result is not None
        self.assertEqual((result.slug, result.ok, result.kind), ("api", True, "code"))
        self.assertEqual(verify.load_result(self.root, "other"), None)


class DirtyTests(VerifyCase):
    def test_the_first_porcelain_line_keeps_its_leading_space(self):
        (self.wt / "src" / "a.py").write_text("a = 2\n")
        self.assertEqual(verify.dirty_paths(str(self.wt)), ["src/a.py"])
        (self.wt / "src" / "z.py").write_text("z = 1\n")
        self.assertEqual(verify.dirty_paths(str(self.wt)), ["src/a.py", "src/z.py"])
        self.commit("src/a.py")
        (self.wt / "src" / "a.py").write_text("a = 3\n")
        self.write_state()
        self.assertEqual(self.verify().returncode, 1)
        data = self.result()
        self.assertEqual(data["dirty"], 1)
        self.assertEqual(data["reasons"], ["1 uncommitted files (e.g. src/a.py); commit or remove them"])

    def test_tracked_herdr_labels_and_the_changelog_file_are_not_dirt(self):
        self.commit(".herdr-pane", "pane-a\n")
        self.commit(".changelog/pending.md", "one\n")
        (self.wt / ".herdr-pane").write_text("pane-b\n")
        (self.wt / ".changelog" / "pending.md").write_text("two\n")
        self.assertEqual(verify.dirty_paths(str(self.wt)), [])
        self.write_state(header=False)
        out = self.verify()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.result()["dirty"], 0)

    def test_a_path_with_a_space_stays_one_path(self):
        self.commit("src/a.py")
        (self.wt / "src" / "a b.py").write_text("x\n")
        self.assertEqual(verify.dirty_paths(str(self.wt)), ["src/a b.py"])
        self.write_state()
        self.assertEqual(self.verify().returncode, 1)
        data = self.result()
        self.assertEqual(data["dirty"], 1)
        self.assertEqual(data["reasons"], ["1 uncommitted files (e.g. src/a b.py); commit or remove them"])

    def test_a_rename_is_its_new_path_only(self):
        self.commit("src/a.py")
        git(self.wt, "mv", "src/a.py", "src/b.py")
        self.assertEqual(verify.dirty_paths(str(self.wt)), ["src/b.py"])
        self.write_state()
        self.assertEqual(self.verify().returncode, 1)
        data = self.result()
        self.assertEqual(data["dirty"], 1)
        self.assertEqual(data["reasons"], ["1 uncommitted files (e.g. src/b.py); commit or remove them"])

    def test_a_non_ascii_path_comes_unquoted(self):
        self.commit("src/a.py")
        (self.wt / "src" / "ünïcode.py").write_text("x\n")
        self.assertEqual(verify.dirty_paths(str(self.wt)), ["src/ünïcode.py"])
        self.write_state()
        self.assertEqual(self.verify().returncode, 1)
        self.assertEqual(self.result()["dirty"], 1)


class LockTests(VerifyCase):
    def hold_lock(self) -> int:
        directory = self.root / "verify"
        directory.mkdir(parents=True, exist_ok=True)
        handle = os.open(directory / "api.lock", os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, handle)
        fcntl.flock(handle, fcntl.LOCK_EX)
        return handle

    def test_bg_exits_zero_and_queues_a_rerun_when_a_run_holds_the_lock(self):
        self.commit("src/a.py")
        self.write_state()
        self.hold_lock()
        out = self.verify("--bg")
        self.assertEqual((out.returncode, out.stdout), (0, "verify already running for api; rerun queued\n"))
        self.assertFalse((self.root / "verify" / "api.json").exists())
        self.assertTrue((self.root / "verify" / "api.rerun").exists())


class RerunTests(VerifyCase):
    def test_needs_rerun_only_when_the_head_moved(self):
        self.assertTrue(verify.needs_rerun(True, "a" * 40, "b" * 40))
        self.assertFalse(verify.needs_rerun(True, "a" * 40, "a" * 40))
        self.assertFalse(verify.needs_rerun(False, "a" * 40, "b" * 40))
        self.assertFalse(verify.needs_rerun(True, "a" * 40, None))

    def test_the_flag_is_consumed_without_a_second_pass_when_the_head_stood_still(self):
        head = self.commit("src/a.py")
        self.write_state()
        flag = self.root / "verify" / "api.rerun"
        flag.parent.mkdir(parents=True)
        flag.write_text("1\n")
        out = self.verify()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertFalse(flag.exists())
        self.assertEqual(self.result()["head"], head)
        self.assertEqual(len(self.inbox()), 1)

    def test_a_queued_rerun_repeats_once_when_the_head_moved(self):
        first = self.commit("src/a.py")
        once = Path(self.tmp.name) / "once"
        flag = self.root / "verify" / "api.rerun"
        flag.parent.mkdir(parents=True)
        check = f"if [ ! -e {once} ]; then touch {once}; echo 1 > {flag}; git commit -q --allow-empty -m more; fi"
        self.write_state(check=check)
        out = self.verify()
        self.assertEqual(out.returncode, 0, out.stderr)
        moved = git(self.wt, "rev-parse", "HEAD")
        self.assertNotEqual(moved, first)
        self.assertEqual(self.result()["head"], moved)
        self.assertFalse(flag.exists())
        self.assertEqual(len(self.inbox()), 2)

    def test_a_flag_written_just_before_the_unlock_is_not_lost(self):
        self.commit("src/a.py")
        self.write_state()
        original = verify._rerun_wanted
        late = {"written": False}

        def rerun_wanted_with_a_late_writer(root, slug, result, worktree):
            found = original(root, slug, result, worktree)
            if not late["written"]:
                late["written"] = True
                git(self.wt, "commit", "-q", "--allow-empty", "-m", "late commit")
                verify.queue_rerun(root, slug)  # the --bg run that lost the lock race
            return found

        with mock.patch.object(verify, "_rerun_wanted", rerun_wanted_with_a_late_writer):
            result = verify.run(self.root, self.slug, 60)
        self.assertEqual(result.head, git(self.wt, "rev-parse", "HEAD"))
        self.assertEqual(result.ahead, 2)
        self.assertFalse((self.root / "verify" / "api.rerun").exists())
        self.assertEqual([event["kind"] for event in self.inbox()], ["progress", "progress"])


class SigtermTests(VerifyCase):
    def test_sigterm_takes_the_check_down_with_it(self):
        self.commit("src/a.py")
        pidfile = Path(self.tmp.name) / "check.pid"
        self.write_state(check=f"echo $$ > {pidfile}; sleep 30")
        proc = subprocess.Popen(
            [str(SCRIPTS / "verify.sh"), self.slug, "--timeout", "60"], env=self.env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(proc.kill if proc.poll() is None else proc.poll)
        deadline = time.monotonic() + 10
        pid = 0
        while time.monotonic() < deadline:
            try:
                pid = int(pidfile.read_text().strip())
                break
            except (OSError, ValueError):
                time.sleep(0.05)
        self.assertNotEqual(pid, 0, "the check never started")
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(timeout=15), verify.SIGTERM_EXIT)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and verify._pid_alive(pid):
            time.sleep(0.05)
        self.assertFalse(verify._pid_alive(pid), f"the check (pid {pid}) survived verify.py")
        self.assertFalse((self.root / "verify" / "api.running").exists())


class BgFailureTests(VerifyCase):
    def test_a_bg_run_that_cannot_inspect_records_a_failure(self):
        plain = Path(self.tmp.name) / "plain"
        plain.mkdir()
        (self.root / f"{self.slug}.json").write_text(json.dumps({
            "slug": self.slug, "terminal": "t9", "worktreePath": str(plain), "base": "master",
            "repoRoot": str(plain), "lead": {"terminal": "t1", "cwd": str(plain)},
            "group": None, "next": False, "baseSha": None, "brief": None, "header": None,
        }))
        out = self.verify("--bg")
        self.assertEqual((out.returncode, out.stderr), (1, ""))
        self.assertTrue(out.stdout.startswith("verify failed: api: cannot find the merge base of master"), out.stdout)
        data = self.result()
        self.assertFalse(data["ok"])
        self.assertEqual(len(data["reasons"]), 1)
        self.assertTrue(data["reasons"][0].startswith("cannot find the merge base of master"))
        self.assertEqual((data["head"], data["base"], data["check"]), ("", "", None))
        [event] = self.inbox()
        self.assertEqual((event["kind"], event["source"]), ("failed", "watcher"))
        self.assertTrue(event["summary"].startswith("verify: cannot find the merge base of master"), event["summary"])

    def test_the_same_failure_without_bg_stays_an_error(self):
        plain = Path(self.tmp.name) / "plain"
        plain.mkdir()
        (self.root / f"{self.slug}.json").write_text(json.dumps({
            "slug": self.slug, "terminal": "t9", "worktreePath": str(plain), "base": "master",
            "repoRoot": str(plain), "lead": {"terminal": "t1", "cwd": str(plain)},
            "group": None, "next": False, "baseSha": None, "brief": None, "header": None,
        }))
        out = self.verify()
        self.assertEqual((out.returncode, out.stdout), (2, ""))
        self.assertTrue(out.stderr.startswith("error: cannot find the merge base of master"), out.stderr)
        self.assertFalse((self.root / "verify" / "api.json").exists())


class ErrorTests(VerifyCase):
    def test_missing_state_names_the_fix(self):
        out = subprocess.run([str(SCRIPTS / "verify.sh"), "nope"], env=self.env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual((out.returncode, out.stdout), (2, ""))
        self.assertEqual(out.stderr, "error: no worker state for 'nope'; check the slug (status.sh --all)\n")

    def test_missing_worktree_names_the_fix(self):
        self.write_state()
        shutil.rmtree(self.wt)
        out = self.verify()
        self.assertEqual((out.returncode, out.stdout), (2, ""))
        self.assertRegex(
            out.stderr,
            r"^error: worktree of 'api' is missing \(.*\); close\.sh api removes the stale registration\n$",
        )

    def test_invalid_slug_is_refused(self):
        out = subprocess.run([str(SCRIPTS / "verify.sh"), "../etc"], env=self.env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual((out.returncode, out.stdout), (2, ""))
        self.assertEqual(out.stderr, "error: invalid slug '../etc'; kebab-case, max 16 chars\n")


class ReportHookTests(VerifyCase):
    def report(self, auto: str) -> subprocess.CompletedProcess:
        env = dict(self.env, LEAD_VERIFY_AUTO=auto)
        return subprocess.run([str(SCRIPTS / "report.sh"), "done", "shipped it"], cwd=str(self.wt), env=env,
                              capture_output=True, text=True, timeout=120)

    def wait_for_result(self, predicate, seconds: float = 10.0) -> dict:
        target = self.root / "verify" / "api.json"
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                data = json.loads(target.read_text())
            except (OSError, ValueError):
                data = None
            if isinstance(data, dict) and predicate(data):
                return data
            time.sleep(0.1)
        log = self.root / "verify" / "api.out"
        detail = log.read_text() if log.is_file() else "no .out log"
        self.fail(f"no verify result after {seconds}s; log: {detail!r}")

    def test_done_starts_verify_when_auto_is_on(self):
        head = self.commit("src/a.py")
        self.write_state()
        out = self.report("1")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout, "ok: lead notified (done) — verify started\n")
        data = self.wait_for_result(lambda item: item.get("head") == head)
        self.assertTrue(data["ok"])

    def test_done_leaves_verify_alone_when_auto_is_off(self):
        self.commit("src/a.py")
        self.write_state()
        out = self.report("0")
        self.assertEqual((out.returncode, out.stdout), (0, "ok: lead notified (done)\n"))
        self.assertFalse((self.root / "verify" / "api.json").exists())

    def test_an_older_result_is_dropped_before_the_new_run(self):
        head = self.commit("src/a.py")
        self.write_state()
        directory = self.root / "verify"
        directory.mkdir(parents=True)
        (directory / "api.json").write_text(json.dumps({"slug": "api", "ok": True, "head": "0" * 40}))
        out = self.report("1")
        self.assertEqual(out.returncode, 0, out.stderr)
        data = self.wait_for_result(lambda item: item.get("head") == head)
        self.assertTrue(data["ok"])

    def test_a_failing_check_reaches_the_inbox_as_a_failed_verify_event(self):
        self.commit("src/a.py")
        self.write_state(check="exit 3")
        out = self.report("1")
        self.assertEqual(out.returncode, 0, out.stderr)
        deadline = time.monotonic() + 10
        event = None
        while time.monotonic() < deadline and event is None:
            event = next((item for item in self.inbox()
                          if item["kind"] == "failed" and str(item["summary"]).startswith("verify:")), None)
            time.sleep(0.1)
        self.assertIsNotNone(event, f"no failed verify event; inbox: {self.inbox()!r}")
        assert event is not None
        self.assertEqual(event["source"], "watcher")
        self.assertIn("check failed (rc 3)", event["summary"])


class KnownFailingTests(VerifyCase):
    """<repo>/.herdr/known-failing.txt: matching failures are baseline, not verify failures."""

    def set_known_failing(self, text: str) -> None:
        main = Path(self.tmp.name) / "main"
        (main / ".herdr").mkdir(parents=True, exist_ok=True)
        (main / ".herdr" / "known-failing.txt").write_text(text, encoding="utf-8")
        state = json.loads((self.root / f"{self.slug}.json").read_text())
        state["repoRoot"] = str(main)
        (self.root / f"{self.slug}.json").write_text(json.dumps(state))

    def test_exact_command_and_summary_regex_is_known_failing_and_verified(self):
        self.commit("src/a.py")
        check = "echo '3 problems (0 errors)'; exit 3"
        self.write_state(check=check)
        self.set_known_failing(f"# baseline failures\n\n{check} :: ^3 problems\n")
        out = self.verify()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("KNOWN-FAILING (baseline)", out.stdout)
        data = self.result()
        self.assertTrue(data["ok"])
        self.assertEqual(data["reasons"], [])
        self.assertEqual((data["check"]["rc"], data["check"]["baseline"]), (3, True))
        self.assertIn("KNOWN-FAILING (baseline)", self.inbox()[0]["summary"])

    def test_a_new_regression_with_a_changed_summary_still_fails(self):
        self.commit("src/a.py")
        check = "echo '4 problems (1 error)'; exit 3"
        self.write_state(check=check)
        self.set_known_failing(f"{check} :: ^3 problems\n")
        out = self.verify()
        self.assertEqual(out.returncode, 1, out.stdout)
        data = self.result()
        self.assertFalse(data["ok"])
        self.assertFalse(data["check"]["baseline"])
        self.assertEqual(
            data["reasons"], ["check failed (rc 3): 4 problems (1 error)"]
        )

    def test_a_prefix_command_or_wrong_command_does_not_match(self):
        self.commit("src/a.py")
        check = "echo legacy-problem; exit 3"
        self.write_state(check=check)
        self.set_known_failing(
            "# baseline failures\n\n"
            + "echo legacy :: legacy-problem\n"  # command is a prefix, not exact
            + f"{check} :: (unclosed\n"  # invalid regex is ignored
            + f"{check} :: ^TypeError:\n"  # different summary
        )
        out = self.verify()
        self.assertEqual(out.returncode, 1)
        data = self.result()
        self.assertFalse(data["ok"])
        self.assertFalse(data["check"]["baseline"])
        self.assertEqual(data["reasons"], ["check failed (rc 3): legacy-problem"])

    def test_a_worktree_local_known_failing_file_is_ignored(self):
        entry = "echo local-ok; exit 3 :: local-ok"
        self.commit("src/a.py")
        self.commit(".herdr/known-failing.txt", entry + "\n")
        hidden = Path(self.tmp.name) / "hidden"
        (hidden / "src").mkdir(parents=True)
        (hidden / "src" / ".keep").write_text("k\n")
        self.write_state(files=("src/**", ".herdr/**"), check="echo local-ok; exit 3")
        state = json.loads((self.root / f"{self.slug}.json").read_text())
        state["repoRoot"] = str(hidden)
        (self.root / f"{self.slug}.json").write_text(json.dumps(state))
        out = self.verify()
        self.assertEqual(out.returncode, 1, out.stdout)
        data = self.result()
        self.assertFalse(data["ok"])
        self.assertFalse(data["check"]["baseline"])
        self.assertEqual(data["reasons"], ["check failed (rc 3): local-ok"])

    def test_missing_repo_root_reads_no_known_failing_file(self):
        self.commit("src/a.py")
        check = "echo boom; exit 3"
        self.write_state(check=check)
        (self.wt / ".herdr").mkdir()
        (self.wt / ".herdr" / "known-failing.txt").write_text(f"{check} :: boom\n")
        state = json.loads((self.root / f"{self.slug}.json").read_text())
        state.pop("repoRoot", None)
        (self.root / f"{self.slug}.json").write_text(json.dumps(state))
        out = self.verify()
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertFalse(self.result()["check"]["baseline"])

    def test_timeout_is_not_a_known_failing_baseline(self):
        self.commit("src/a.py")
        check = "echo slow; sleep 30"
        self.write_state(check=check)
        self.set_known_failing(f"{check} :: slow\n")
        out = self.verify("--timeout", "1")
        self.assertEqual(out.returncode, 1)
        self.assertEqual(self.result()["reasons"], ["check timed out after 1 s"])


class ClipTests(unittest.TestCase):
    def test_clip_keeps_reasons_short(self):
        clipped = verify.clip("x" * (verify.REASON_MAX + 10), verify.REASON_MAX)
        self.assertEqual(len(clipped), verify.REASON_MAX)
        self.assertTrue(clipped.endswith("…"))
        self.assertEqual(verify.clip("short", verify.REASON_MAX), "short")

    def test_default_timeout_comes_from_the_environment(self):
        self.assertEqual(verify.default_timeout(), verify.DEFAULT_TIMEOUT)
        os.environ["LEAD_VERIFY_TIMEOUT"] = "42"
        self.addCleanup(os.environ.pop, "LEAD_VERIFY_TIMEOUT", None)
        self.assertEqual(verify.default_timeout(), 42)
        os.environ["LEAD_VERIFY_TIMEOUT"] = "nope"
        self.assertEqual(verify.default_timeout(), verify.DEFAULT_TIMEOUT)


class ReportTimeoutTests(unittest.TestCase):
    def test_the_wrapper_budgets_every_pass_a_run_can_make(self):
        self.assertEqual(verify.MAX_PASSES, report.RERUN_PASSES)

    def test_wrapper_timeout_covers_two_check_timeouts_plus_grace(self):
        self.assertEqual(report.wrapper_timeout(),
                         report.RERUN_PASSES * verify.DEFAULT_TIMEOUT + report.WRAPPER_GRACE)
        os.environ["LEAD_VERIFY_TIMEOUT"] = "1800.5"
        self.addCleanup(os.environ.pop, "LEAD_VERIFY_TIMEOUT", None)
        self.assertEqual(report.wrapper_timeout(), 3661)


class SchemaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.schema = json.loads((SCHEMAS / "verify-result.v1.json").read_text(encoding="utf-8"))
        self.fields = [field.name for field in dataclasses.fields(verify.VerifyResult)]
        self.check_fields = [field.name for field in dataclasses.fields(verify.CheckRun)]

    def test_properties_match_the_dataclass_fields(self):
        self.assertEqual(list(self.schema["properties"]), self.fields)
        self.assertEqual(self.schema["required"], self.fields)
        self.assertIs(self.schema["additionalProperties"], False)
        self.assertEqual(self.schema["$schema"], "https://json-schema.org/draft/2020-12/schema")

    def test_check_schema_matches_the_check_run_dataclass(self):
        check = self.schema["properties"]["check"]
        objects = [option for option in check["oneOf"] if option.get("type") == "object"]
        self.assertEqual(len(objects), 1)
        self.assertEqual(list(objects[0]["properties"]), self.check_fields)
        # baseline is kept for old/new results but is optional, so pre-baseline results validate.
        self.assertEqual(objects[0]["required"], [name for name in self.check_fields if name != "baseline"])
        self.assertIn({"type": "null"}, check["oneOf"])

    def test_check_without_baseline_still_validates(self):
        raw = self.valid()
        raw["check"] = {"cmd": "true", "rc": 0, "timed_out": False, "secs": 0.1}
        result = verify.from_dict(raw)
        assert result.check is not None
        self.assertFalse(result.check.baseline)

    def test_limits_match_the_code(self):
        properties = self.schema["properties"]
        self.assertEqual(properties["reasons"]["items"]["maxLength"], verify.REASON_MAX)
        self.assertEqual(properties["outside"]["maxItems"], verify.OUTSIDE_MAX)
        self.assertEqual(properties["v"], {"const": verify.VERSION})
        self.assertEqual(properties["kind"]["enum"], [kind.value for kind in brief.Kind])

    def valid(self) -> dict:
        return {
            "v": 1, "slug": "api", "ok": True, "at": 0.0, "head": "a" * 40, "base": "b" * 40,
            "ahead": 1, "dirty": 0, "kind": "code", "limited": False, "outside": [], "check": None,
            "reasons": [],
        }

    def test_to_dict_round_trips_through_from_dict(self):
        result = verify.VerifyResult(
            v=1, slug="api", ok=False, at=1.5, head="a" * 40, base="b" * 40, ahead=0, dirty=2,
            kind="code", limited=False, outside=("x",), reasons=("r",),
            check=verify.CheckRun(cmd="true", rc=0, timed_out=False, secs=0.25),
        )
        data = verify.to_dict(result)
        self.assertEqual(list(data), self.fields)
        self.assertEqual(verify.from_dict(json.loads(json.dumps(data))), result)
        self.assertEqual(list(data["check"]), self.check_fields)

    def test_from_dict_rejects_unknown_missing_and_mistyped_fields(self):
        cases: list[tuple[dict, str]] = []
        extra = self.valid()
        extra["nope"] = 1
        cases.append((extra, "unknown field(s): nope"))
        missing = self.valid()
        del missing["ahead"]
        cases.append((missing, "missing field(s): ahead"))
        mistyped = self.valid()
        mistyped["ahead"] = "1"
        cases.append((mistyped, "ahead must be an integer >= 0"))
        flag = self.valid()
        flag["ok"] = "yes"
        cases.append((flag, "ok must be true or false"))
        kind = self.valid()
        kind["kind"] = "chore"
        cases.append((kind, "kind must be one of code, research, review"))
        version = self.valid()
        version["v"] = 2
        cases.append((version, "v must be 1"))
        outside = self.valid()
        outside["outside"] = [1]
        cases.append((outside, "outside must be a list of strings"))
        check = self.valid()
        check["check"] = {"cmd": "x"}
        cases.append((check, "check is missing field(s): rc, timed_out, secs"))
        check_extra = self.valid()
        check_extra["check"] = {"cmd": "x", "rc": 0, "timed_out": False, "secs": 0.1, "extra": 1}
        cases.append((check_extra, "check has unknown field(s): extra"))
        for raw, reason in cases:
            with self.subTest(reason=reason):
                with self.assertRaises(ValueError) as raised:
                    verify.from_dict(raw)
                self.assertEqual(str(raised.exception), reason)
        for raw in ([], "x", None):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError) as raised:
                    verify.from_dict(raw)
                self.assertEqual(str(raised.exception), "verify result must be a JSON object")


if __name__ == "__main__":
    unittest.main()
