"""End-to-end dry run of the lead quality loop (S9): plan → spawn → report → verify → review → fix.

One plan ``demo-plan`` over a temp repo ``demo``: task ``a``, then ``b`` and ``c`` in group ``bc``.
The test drives the real scripts (``plan.sh``, ``spawn.sh`` inside it, ``report.sh``, ``verify.sh``,
``review-pack.sh``, ``fix.sh``, ``where.sh``) and plays every worker itself: it commits inside the
worktree and runs the worker's own report command. Nothing leaves the machine: ``hc`` and ``pi`` are
fakes from ``tests/e2e_bin/``, ``HOME`` is a temp dir (spawn puts the worktree under
``$HOME/.herdr/worktrees/demo/<slug>``), every state dir is under the same temp dir and
``PI_LEAD_TEST=1`` keeps the founder's real state untouched. No terminal and no watcher is created:
``HC_TERMINAL_ID`` is empty, so spawn skips ``watch.sh``.

Every command and its output is printed as a transcript that can be pasted into a report.

Run: cd tests && timeout 300 python3 -m unittest -v test_lead_e2e
"""

import _isolate  # noqa: F401  (first: sets PI_LEAD_TEST and temp state dirs)
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
SCRIPTS = SKILL / "scripts"
E2E_BIN = HERE / "e2e_bin"

REPO_NAME = "demo"
PLAN = "demo-plan"
GROUP = "bc"


def brief(slug: str, files: str, check: str, group: str = "") -> str:
    """A brief whose front matter is the header ``lib/brief.py`` validates (templates/worker-brief.md)."""
    return (
        "---\n"
        f"slug: {slug}\n"
        'base: ""\n'
        f"files: [{files}]\n"
        f'check: "{check}"\n'
        "blocked_by: []\n"
        f'group: "{group}"\n'
        "role: impl\n"
        "kind: code\n"
        "---\n"
        f"# {slug}\n\n"
        f"Write `{files}` and run `{check}` before reporting done.\n"
    )


class LeadEndToEndTests(unittest.TestCase):
    """One temp repo, one temp state tree, fakes for hc/pi; the test is the worker."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="lead-e2e-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.state = self.root / "state"
        self.watchers = self.state / "worktree-watchers"
        self.ledger_dir = self.state / "ledger"
        self.plans_dir = self.state / "plans"
        self.reviews_dir = self.state / "reviews"
        self.lessons_dir = self.state / "lessons"
        for directory in (self.watchers, self.ledger_dir, self.plans_dir, self.reviews_dir, self.lessons_dir):
            directory.mkdir(parents=True)
        self.hc_dir = self.root / "e2e_hc"
        self.briefs = self.root / "briefs"
        self.briefs.mkdir()
        for name in ("hc", "pi"):
            fake = E2E_BIN / name
            fake.chmod(fake.stat().st_mode | 0o111)
        self.env = self._env()
        self.repo = self._make_repo()
        self.base_sha = self.git("rev-parse", "HEAD")

    # --- fixtures ---
    def _env(self) -> dict[str, str]:
        """The whole run's environment: temp HOME, fake hc/pi first on PATH, temp state dirs."""
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("LEAD_")
            and key not in ("HC_TERMINAL_ID", "FAKE_HC_DIR", "FAKE_HC_SEND_SLEEP", "FAKE_HC_SEND_FAIL")
        }
        env.update(
            HOME=str(self.home),
            PATH=str(E2E_BIN) + os.pathsep + os.environ.get("PATH", ""),
            PI_LEAD_TEST="1",
            FAKE_HC_DIR=str(self.hc_dir),
            WORKTREE_WATCHERS_DIR=str(self.watchers),
            LEDGER_DIR=str(self.ledger_dir),
            LEAD_PLANS_DIR=str(self.plans_dir),
            LEAD_REVIEWS_DIR=str(self.reviews_dir),
            LEAD_LESSONS_DIR=str(self.lessons_dir),
            LEAD_OC_FALLBACK="0",  # pick-model.sh never reads the real quota cache
            LEAD_VERIFY_AUTO="0",  # report.sh done must not start a detached verify
            HC_TERMINAL_ID="",  # no lead terminal: spawn starts no watcher
        )
        return env

    def _make_repo(self) -> Path:
        repo = self.root / REPO_NAME
        repo.mkdir()
        self.git("init", "-q", "-b", "master", cwd=repo)
        self.git("config", "user.name", "Lead Test", cwd=repo)
        self.git("config", "user.email", "lead-test@example.invalid", cwd=repo)
        (repo / "README.md").write_text("base\n", encoding="utf-8")
        self.git("add", "README.md", cwd=repo)
        self.git("commit", "-q", "-m", "base", cwd=repo)
        return repo

    # --- helpers ---
    def git(self, *args: str, cwd: Path | None = None) -> str:
        workdir = cwd or self.repo
        done = subprocess.run(
            ["git", "-C", str(workdir), *args],
            cwd=str(workdir),
            env=self.env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(done.returncode, 0, f"git {' '.join(args)} in {workdir}: {done.stderr}")
        return done.stdout.strip()

    def step(
        self,
        argv: list[object],
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        expect: int = 0,
    ) -> subprocess.CompletedProcess[str]:
        """Run one command, print the transcript line, and check its exit status."""
        command = [str(item) for item in argv]
        display = " ".join(command)
        done = subprocess.run(
            command,
            cwd=str(cwd or self.repo),
            env=env or self.env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        output = (done.stdout + done.stderr).strip()
        print(f"$ {display}\n{output}", flush=True)
        self.assertEqual(done.returncode, expect, f"{display}: {output}")
        return done

    def state_of(self, slug: str) -> dict[str, Any]:
        return json.loads((self.watchers / f"{slug}.json").read_text(encoding="utf-8"))

    def worktree_of(self, slug: str) -> Path:
        return Path(self.state_of(slug)["worktreePath"])

    def sends(self) -> list[dict[str, Any]]:
        path = self.hc_dir / "sends.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def hc_calls(self, command: str) -> list[list[str]]:
        path = self.hc_dir / "calls.jsonl"
        if not path.exists():
            return []
        parsed = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [call for call in parsed if call and call[0] == command]

    def inbox(self, slug: str) -> list[dict[str, Any]]:
        path = self.watchers / "inbox" / f"{slug}.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def verify_result(self, slug: str) -> dict[str, Any]:
        return json.loads((self.watchers / "verify" / f"{slug}.json").read_text(encoding="utf-8"))

    def worker_commit(self, slug: str, relative: str, content: str) -> str:
        """What the worker does: write a file inside its ``files`` globs and commit it."""
        worktree = self.worktree_of(slug)
        target = worktree / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        self.git("add", relative, cwd=worktree)
        self.git("commit", "-q", "-m", f"{slug}: write {relative}", cwd=worktree)
        return self.git("rev-parse", "HEAD", cwd=worktree)

    def worker_report_done(self, slug: str, text: str) -> subprocess.CompletedProcess[str]:
        """What the worker does last: report.sh done from inside its own worktree."""
        return self.step([SCRIPTS / "report.sh", "done", text], cwd=self.worktree_of(slug))

    def where(self) -> str:
        """What the lead sees: where.sh from the repo root, workers matched by cwd, not terminal."""
        env = dict(self.env)
        env.pop("HC_TERMINAL_ID", None)
        return self.step([SCRIPTS / "where.sh"], cwd=self.repo, env=env).stdout

    # --- the flow ---
    def test_plan_verify_fix_complete(self) -> None:
        brief_a = self.briefs / "a.md"
        brief_a.write_text(brief("a", "a/**", "test -f a/done.txt"), encoding="utf-8")
        brief_b = self.briefs / "b.md"
        brief_b.write_text(brief("b", "b/**", "test -f b/done.txt", GROUP), encoding="utf-8")
        brief_c = self.briefs / "c.md"
        brief_c.write_text(brief("c", "c/**", "grep -q fixed c/done.txt", GROUP), encoding="utf-8")

        # 1. one plan: a first, then b and c, both blocked by a and together in group bc
        self.step([SCRIPTS / "plan.sh", "add", PLAN, "--slug", "a", "--brief", brief_a,
                   "--repo", self.repo, "--base", "master"])
        plan_file = self.plans_dir / REPO_NAME / f"{PLAN}.json"
        self.assertTrue(plan_file.is_file(), f"no plan at {plan_file}")
        self.step([SCRIPTS / "plan.sh", "add", PLAN, "--slug", "b", "--brief", brief_b,
                   "--blocked-by", "a", "--group", GROUP])
        self.step([SCRIPTS / "plan.sh", "add", PLAN, "--slug", "c", "--brief", brief_c,
                   "--blocked-by", "a", "--group", GROUP])
        listing = self.step([SCRIPTS / "plan.sh", "ls", PLAN]).stdout
        self.assertIn(f"{PLAN}: 0/3 verified", listing)

        # 2. next starts only a; it forks the pinned base and its Pi terminal gets the brief
        started = self.step([SCRIPTS / "plan.sh", "next", PLAN]).stdout
        self.assertIn("started a (impl)", started)
        self.assertNotIn("started b", started)
        self.assertNotIn("started c", started)
        self.assertEqual(self.worktree_of("a"), self.home / ".herdr" / "worktrees" / REPO_NAME / "a")
        state_a = self.state_of("a")
        self.assertEqual(state_a["baseSha"], self.base_sha)
        self.assertTrue(state_a["next"], "a has dependents, so its completion wakes the lead")
        [run_a] = self.hc_calls("run")
        self.assertEqual(run_a[run_a.index("--name") + 1], "a")
        self.assertTrue(any("--model" in argument for argument in run_a), "a must run a Pi")
        sends_a = [send for send in self.sends() if send["name"] == "a"]
        self.assertEqual(len(sends_a), 1, sends_a)
        self.assertIn("slug: a", sends_a[0]["text"])
        self.assertIn(f"base: {self.base_sha}", sends_a[0]["text"])
        self.assertFalse((self.watchers / "b.json").exists(), "b is blocked by a")
        self.assertFalse((self.watchers / "c.json").exists(), "c is blocked by a")

        # 3. next is idempotent: a is running, so nothing is started a second time
        runs_before = len(self.hc_calls("run"))
        again = self.step([SCRIPTS / "plan.sh", "next", PLAN]).stdout
        self.assertIn("nothing ready; running: a", again)
        self.assertNotIn("started", again)
        self.assertEqual(len(self.hc_calls("run")), runs_before)
        self.assertFalse((self.watchers / "b.json").exists())

        # 4. worker a: commit inside a/**, report done, verify passes
        head_a = self.worker_commit("a", "a/done.txt", "done\n")
        self.worker_report_done("a", "a finished")
        verified_a = self.step([SCRIPTS / "verify.sh", "a"]).stdout
        self.assertIn("verified: a", verified_a)
        result_a = self.verify_result("a")
        self.assertTrue(result_a["ok"])
        self.assertEqual(result_a["head"], head_a)
        self.assertEqual(result_a["base"], self.base_sha)
        progress_a = [event for event in self.inbox("a")
                      if event["kind"] == "progress" and event["source"] == "watcher"
                      and event["summary"].startswith("verify: ok")]
        self.assertEqual(len(progress_a), 1, self.inbox("a"))

        # 5. next starts b and c in group bc; neither of them wakes the lead (--next stays off)
        started_bc = self.step([SCRIPTS / "plan.sh", "next", PLAN]).stdout
        self.assertIn("started b (impl, bc)", started_bc)
        self.assertIn("started c (impl, bc)", started_bc)
        for slug in ("b", "c"):
            state = self.state_of(slug)
            self.assertEqual(state["group"], GROUP)
            self.assertFalse(state["next"], f"{slug} has no dependents")
            self.assertEqual(state["baseSha"], self.base_sha)

        # 6. worker b passes
        head_b = self.worker_commit("b", "b/done.txt", "done\n")
        self.worker_report_done("b", "b finished")
        self.assertIn("verified: b", self.step([SCRIPTS / "verify.sh", "b"]).stdout)
        self.assertEqual(self.verify_result("b")["head"], head_b)

        # 7. worker c's check fails: verify exits 1 and a watcher event wakes the lead
        head_c1 = self.worker_commit("c", "c/done.txt", "broken\n")
        self.worker_report_done("c", "c finished")
        failed_c = self.step([SCRIPTS / "verify.sh", "c"], expect=1).stdout
        self.assertIn("verify failed: c", failed_c)
        result_c = self.verify_result("c")
        self.assertFalse(result_c["ok"])
        self.assertEqual(result_c["head"], head_c1)
        self.assertIn("check failed", result_c["reasons"][0])
        failed_events = [event for event in self.inbox("c")
                         if event["kind"] == "failed" and event["source"] == "watcher"]
        self.assertEqual(len(failed_events), 1, self.inbox("c"))
        self.assertTrue(failed_events[0]["summary"].startswith("verify: "), failed_events[0]["summary"])
        self.assertIn("check failed", failed_events[0]["summary"])

        # 7b. the lead's view before the fix: c is listed unverified with its reason, and the
        # plan is not complete, so where.sh still prints its line (inside RUNNING)
        where_unfixed = self.where()
        self.assertRegex(where_unfixed, r"(?m)^DONE, UNVERIFIED: c \(verify failed: check failed")
        plan_lines = [line for line in where_unfixed.splitlines() if f"PLAN {PLAN}:" in line]
        self.assertEqual(len(plan_lines), 1, where_unfixed)
        self.assertIn("2/3 verified", plan_lines[0])

        # 8. the review pack carries the verify failure
        pack_one = Path(self.step([SCRIPTS / "review-pack.sh", "c"]).stdout.strip())
        self.assertEqual(pack_one, self.reviews_dir / "c" / "pack-1.md")
        pack_one_text = pack_one.read_text(encoding="utf-8")
        self.assertIn("FAILED: check failed", pack_one_text)
        self.assertEqual(self.verify_result("c")["head"], head_c1)

        # 9. fix round 1: exactly one message, to c's Pi terminal, never to a watcher
        findings = self.root / "findings.md"
        findings.write_text("P1 | c/done.txt:1 | check fails | write fixed\n", encoding="utf-8")
        sends_before = len(self.sends())
        fixed = self.step([SCRIPTS / "fix.sh", "c", findings]).stdout
        self.assertIn("fix round 1/4 for c", fixed)
        new_sends = self.sends()[sends_before:]
        self.assertEqual(len(new_sends), 1, new_sends)
        self.assertEqual(new_sends[0]["name"], "c")
        self.assertEqual(new_sends[0]["to"], self.state_of("c")["terminal"])
        self.assertIn("Fix round 1/4", new_sends[0]["text"])
        self.assertIn("P1 | c/done.txt:1", new_sends[0]["text"])
        self.assertEqual([send for send in self.sends() if str(send["name"]).startswith("lw-")], [],
                         "a message reached a watcher terminal")
        state_c = self.state_of("c")
        self.assertEqual(state_c["fix"]["round"], 1)
        self.assertEqual(state_c["fix"]["history"][-1]["fromHead"], head_c1)
        self.assertFalse((self.watchers / "done" / "c.json").exists(), "the old done marker must go")
        self.assertFalse((self.watchers / "verify" / "c.json").exists(), "the old verify result must go")

        # 10. worker c fixes it; the second pack reviews only the fix diff
        head_c2 = self.worker_commit("c", "c/done.txt", "fixed\n")
        self.worker_report_done("c", "c fixed")
        self.assertIn("verified: c", self.step([SCRIPTS / "verify.sh", "c"]).stdout)
        self.assertEqual(self.verify_result("c")["head"], head_c2)
        pack_two = Path(self.step([SCRIPTS / "review-pack.sh", "c"]).stdout.strip())
        self.assertEqual(pack_two, self.reviews_dir / "c" / "pack-2.md")
        pack_two_text = pack_two.read_text(encoding="utf-8")
        self.assertIn(f"Range: {head_c1}..{head_c2}", pack_two_text)
        self.assertIn("fix round 1 diff only", pack_two_text)

        # 11. the plan is complete and every task is verified
        complete = self.step([SCRIPTS / "plan.sh", "next", PLAN]).stdout
        self.assertIn(f"plan complete: {PLAN}", complete)
        listing = self.step([SCRIPTS / "plan.sh", "ls", PLAN]).stdout
        self.assertIn("3/3 verified", listing)
        for slug in ("a", "b", "c"):
            self.assertRegex(listing, rf"(?m)^{slug}  verified  ")

        # 12. where.sh catches the lead up: one verified section naming every branch, and no plan
        # line at all — where.py drops a plan with nothing left to do
        where = self.where()
        verified_lines = [line for line in where.splitlines()
                          if line.startswith("VERIFIED, WAITING FOR MERGE:")]
        self.assertEqual(len(verified_lines), 1, where)
        for slug in ("a", "b", "c"):
            self.assertRegex(verified_lines[0], rf"(?:^|: |, ){slug} \(")
        self.assertNotIn(f"PLAN {PLAN}", where, "a complete plan stays out of the view")
        self.assertNotIn("DONE, UNVERIFIED", where)


if __name__ == "__main__":
    unittest.main()
