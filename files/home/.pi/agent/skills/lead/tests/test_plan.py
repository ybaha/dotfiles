"""plan.py / plan.sh: plans with dependencies — statuses from the world, and ``next``.

The acceptance shape is A → (B ‖ C): ``next`` starts only A, A is verified by a done
marker plus a verify result, then ``next`` starts B and C, and the plan is complete once
their branches are merged. Everything outside the temp repo and temp state dir is faked:
``LEAD_SPAWN_SH`` points at a script that logs its argv and writes a worker state file.
"""

import _isolate  # noqa: F401  (first: it points every state dir at one temp dir)

import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
LIB = SKILL / "lib"
SCRIPTS = SKILL / "scripts"
SCHEMAS = SKILL / "schemas"

sys.path.insert(0, str(LIB))
import plan  # noqa: E402
import verify  # noqa: E402

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]

FAKE_SPAWN = '''#!/usr/bin/env python3
"""Fake spawn.sh: refuse when told to, else log argv and register the worker as running.

Like the real spawn.sh it creates ``worktree/<slug>`` at the base sha, so a fresh worker
already has a branch that is an ancestor of the base.
"""
import json, os, subprocess, sys, time

argv = sys.argv[1:]
slug = argv[argv.index("--slug") + 1]
if os.environ.get("LEAD_SPAWN_FAIL") == slug:
    sys.exit(3)
if os.environ.get("LEAD_SPAWN_SLEEP") == slug:
    time.sleep(30)
with open(os.environ["LEAD_SPAWN_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(argv) + "\\n")
repo = argv[argv.index("--repo") + 1]
base = argv[argv.index("--base") + 1]
base_sha = subprocess.run(["git", "-C", repo, "rev-parse", base], capture_output=True, text=True).stdout.strip()
subprocess.run(["git", "-C", repo, "branch", "worktree/" + slug, base_sha], capture_output=True, text=True)
root = os.environ["WORKTREE_WATCHERS_DIR"]
with open(os.path.join(root, slug + ".json"), "w", encoding="utf-8") as handle:
    json.dump({"slug": slug, "terminal": "t-" + slug, "worktreePath": os.environ["LEAD_REPO"],
               "base": base, "baseSha": base_sha}, handle)
if os.environ.get("LEAD_SPAWN_FAIL_AFTER") == slug:
    sys.exit(4)  # fails after the branch and the state exist, like a real wonky spawn
if os.environ.get("LEAD_SPAWN_UNDELIVERED") == slug:
    # like the real spawn.sh: the worktree and terminal exist, the brief never reached the worker
    brief = argv[argv.index("--brief") + 1]
    print("slug=" + slug)
    print("terminal=t-" + slug)
    print("ERROR: " + slug + " did not receive its brief (no turn started within 1 s);"
          " run: tell.sh " + slug + " --file " + brief)
    sys.exit(1)
'''


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run([*GIT, "-C", str(cwd), *args], capture_output=True, text=True, check=True, timeout=60)
    return done.stdout.strip()


class PlanCase(unittest.TestCase):
    """A temp repo named ``repo``, a temp state dir, briefs and a fake spawn.sh."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.repo = base / "repo"
        subprocess.run([*GIT, "init", "-q", "-b", "master", str(self.repo)], check=True, timeout=60)
        (self.repo / "README.md").write_text("base\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "c0")
        self.root = base / "state"
        self.root.mkdir()
        self.plans = base / "plans"
        self.briefs = base / "briefs"
        self.briefs.mkdir()
        for slug in ("a", "b", "c"):
            (self.briefs / f"{slug}.md").write_text(f"# {slug}\n")
        self.spawn_log = base / "spawn.jsonl"
        self.spawn = base / "spawn.sh"
        self.spawn.write_text(FAKE_SPAWN)
        self.spawn.chmod(0o755)
        self.env = dict(
            os.environ,
            WORKTREE_WATCHERS_DIR=str(self.root),
            LEAD_PLANS_DIR=str(self.plans),
            LEAD_SPAWN_SH=str(self.spawn),
            LEAD_SPAWN_LOG=str(self.spawn_log),
            LEAD_REPO=str(self.repo),
        )
        self.env.pop("LEAD_SPAWN_FAIL", None)
        self.env.pop("LEAD_SPAWN_FAIL_AFTER", None)
        self.env.pop("LEAD_SPAWN_UNDELIVERED", None)
        self.env.pop("LEAD_SPAWN_SLEEP", None)
        self.env.pop("LEAD_PLAN_SPAWN_TIMEOUT", None)

    # --- helpers --------------------------------------------------------------

    def run_plan(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(SCRIPTS / "plan.sh"), *args],
            cwd=str(self.repo),
            env=env or self.env,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def add(self, *args: str, name: str = "demo") -> subprocess.CompletedProcess:
        return self.run_plan("add", name, *args)

    def add_task(self, slug: str, *extra: str, name: str = "demo") -> None:
        done = self.add("--slug", slug, "--brief", str(self.briefs / f"{slug}.md"), *extra, name=name)
        self.assertEqual(done.returncode, 0, done.stderr)

    def store(self, name: str = "demo") -> dict:
        return json.loads((self.plans / self.repo.name / f"{name}.json").read_text())

    def statuses(self, name: str = "demo") -> dict[str, str]:
        return {task["slug"]: task["status"] for task in self.store(name)["tasks"]}

    def spawns(self) -> list[list[str]]:
        if not self.spawn_log.is_file():
            return []
        return [json.loads(line) for line in self.spawn_log.read_text().splitlines() if line.strip()]

    def add_branch(self, slug: str) -> str:
        """Puts one commit on ``worktree/<slug>`` (it may already exist at the base sha)."""
        git(self.repo, "checkout", "-q", "-B", f"worktree/{slug}", "master")
        (self.repo / f"{slug}.txt").write_text(f"{slug}\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", f"work {slug}")
        head = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "checkout", "-q", "master")
        return head

    def merge_branch(self, slug: str) -> None:
        git(self.repo, "merge", "--no-ff", "-q", "-m", f"merge {slug}", f"worktree/{slug}")

    def write_done(self, slug: str, head: str) -> None:
        directory = self.root / "done"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{slug}.json").write_text(json.dumps({"slug": slug, "sha": head, "ahead": 1, "dirty": 0}))

    def write_verify(self, slug: str, head: str, ok: bool = True, limited: bool = False) -> None:
        """A verify result built from ``verify.VerifyResult`` so it stays in sync with the module."""
        reasons: tuple[str, ...] = ()
        if limited:
            reasons = ("no brief header",)
        elif not ok:
            reasons = ("check failed (rc 1): boom",)
        result = verify.VerifyResult(
            v=1,
            slug=slug,
            ok=ok,
            at=0.0,
            head=head,
            base=git(self.repo, "rev-parse", "master"),
            ahead=1,
            dirty=0,
            kind="code",
            limited=limited,
            outside=(),
            check=None,
            reasons=reasons,
        )
        verify.write_result(self.root, result)

    def write_state(self, slug: str, **extra: object) -> None:
        (self.root / f"{slug}.json").write_text(
            json.dumps({"slug": slug, "worktreePath": str(self.repo), **extra})
        )

    def verify_task(self, slug: str) -> str:
        head = self.add_branch(slug)
        self.write_done(slug, head)
        self.write_verify(slug, head)
        return head

    def add_base_tip_branch(self, slug: str) -> str:
        """What spawn.sh leaves behind: ``worktree/<slug>`` at the base sha, nothing committed."""
        git(self.repo, "branch", f"worktree/{slug}", "master")
        return git(self.repo, "rev-parse", "master")

    def plan_file(self, name: str = "demo") -> Path:
        return self.plans / self.repo.name / f"{name}.json"

    def plan_dir(self) -> Path:
        return self.plans / self.repo.name


class AddTests(PlanCase):
    def test_add_creates_the_plan_and_appends_the_task(self):
        out = self.add_task_line("a")
        self.assertEqual(out.stdout, "added a to demo (1 tasks)\n")
        data = self.store()
        self.assertEqual((data["v"], data["project"], data["name"]), (1, "repo", "demo"))
        self.assertEqual(data["repo"], str(self.repo))
        self.assertEqual(data["base"], "master")
        self.assertIs(data["merge_required"], False)
        [task] = data["tasks"]
        self.assertEqual(
            task,
            {
                "slug": "a",
                "brief": str((self.briefs / "a.md").resolve()),
                "role": "impl",
                "group": None,
                "blocked_by": [],
                "status": "pending",
                "reason": None,
            },
        )

    def add_task_line(self, slug: str) -> subprocess.CompletedProcess:
        return self.add("--slug", slug, "--brief", str(self.briefs / f"{slug}.md"))

    def test_role_group_and_dependencies_are_stored(self):
        self.add_task("a")
        self.add_task("b", "--role", "oc", "--group", "api", "--blocked-by", "a")
        tasks = self.store()["tasks"]
        self.assertEqual((tasks[1]["role"], tasks[1]["group"], tasks[1]["blocked_by"]), ("oc", "api", ["a"]))

    def test_a_duplicate_slug_is_one_line(self):
        self.add_task("a")
        out = self.add_task_line("a")
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stderr, "plan: duplicate task slug 'a'; each task needs its own slug\n")

    def test_an_unknown_dependency_is_one_line_and_saves_nothing(self):
        out = self.add("--slug", "b", "--brief", str(self.briefs / "b.md"), "--blocked-by", "zzz")
        self.assertEqual(out.returncode, 2)
        self.assertEqual(
            out.stderr,
            "plan: task b is blocked by unknown task 'zzz'; add tasks in dependency order (the dependency first)\n",
        )
        self.assertFalse((self.plans / self.repo.name / "demo.json").exists())

    def test_a_bad_plan_name_is_one_line(self):
        out = self.add("--slug", "a", "--brief", str(self.briefs / "a.md"), name="Demo Plan")
        self.assertEqual(out.returncode, 2)
        self.assertEqual(
            out.stderr,
            "invalid plan name 'Demo Plan'; lowercase a-z0-9_-, start with a letter or digit, max 32 chars\n",
        )

    def test_a_bad_slug_a_bad_group_and_a_missing_brief_are_one_line(self):
        bad_slug = self.add("--slug", "API", "--brief", str(self.briefs / "a.md"))
        self.assertEqual(bad_slug.returncode, 2)
        self.assertEqual(bad_slug.stderr, "plan: invalid task slug 'API'; kebab-case a-z0-9, max 16 chars\n")
        bad_group = self.add("--slug", "a", "--brief", str(self.briefs / "a.md"), "--group", "API")
        self.assertEqual(bad_group.returncode, 2)
        self.assertEqual(
            bad_group.stderr, "plan: task a has an invalid group 'API'; lowercase a-z0-9_-, max 32 chars\n"
        )
        missing = self.add("--slug", "a", "--brief", str(self.briefs / "nope.md"))
        self.assertEqual(missing.returncode, 2)
        self.assertIn("brief file not found:", missing.stderr)
        self.assertTrue(missing.stderr.endswith("; write the brief first\n"))

    def test_a_dependency_naming_a_later_task_is_refused(self):
        """Deps must exist: adding the blocked task first tells the lead to reorder."""
        out = self.add("--slug", "b", "--brief", str(self.briefs / "b.md"), "--blocked-by", "a")
        self.assertEqual(out.returncode, 2)
        self.assertIn("add tasks in dependency order", out.stderr)

    def test_a_slug_whose_branch_already_exists_is_refused(self):
        """A reused slug would reuse the old branch: a merged one reads as MERGED on day one,
        so its dependents start on stale work. Same rule as spawn.sh."""
        self.add_base_tip_branch("a")
        out = self.add_task_line("a")
        self.assertEqual(out.returncode, 2)
        self.assertEqual(
            out.stderr,
            f"error: branch worktree/a already exists in {self.repo};"
            " pick a new slug or delete the old branch\n",
        )
        self.assertFalse(self.plan_file().exists())


class LoadTests(unittest.TestCase):
    """Strict reading and semantic validation, straight from the module."""

    def task(self, slug: str, *, blocked_by: tuple[str, ...] = (), status: plan.Status = plan.Status.PENDING) -> plan.Task:
        return plan.Task(slug=slug, brief="/tmp/b.md", role="impl", group=None, blocked_by=blocked_by, status=status)

    def make(self, *tasks: plan.Task, merge_required: bool = False) -> plan.Plan:
        return plan.Plan(
            v=1, project="repo", name="demo", repo="/tmp/repo", base="master",
            merge_required=merge_required, tasks=list(tasks),
        )

    def test_a_cycle_names_the_path(self):
        bad = self.make(self.task("a", blocked_by=("b",)), self.task("b", blocked_by=("a",)))
        with self.assertRaises(plan.PlanError) as caught:
            plan.validate(bad)
        self.assertEqual(str(caught.exception), "plan: cycle a -> b -> a; remove one blocked_by")

    def test_a_self_dependency_is_one_line(self):
        with self.assertRaises(plan.PlanError) as caught:
            plan.validate(self.make(self.task("a", blocked_by=("a",))))
        self.assertEqual(str(caught.exception), "plan: task a is blocked by itself; remove it from blocked_by")

    def test_from_dict_is_strict(self):
        good = plan.to_dict(self.make(self.task("a")))
        self.assertEqual(plan.to_dict(plan.plan_from_dict(good)), good)
        unknown = dict(good, extra=1)
        with self.assertRaises(plan.PlanError) as caught:
            plan.plan_from_dict(unknown)
        self.assertIn("unknown field(s) extra", str(caught.exception))
        missing = {key: value for key, value in good.items() if key != "base"}
        with self.assertRaises(plan.PlanError) as caught:
            plan.plan_from_dict(missing)
        self.assertIn("missing field(s) base", str(caught.exception))
        with self.assertRaises(plan.PlanError) as caught:
            plan.plan_from_dict(dict(good, v=2))
        self.assertIn("v must be 1", str(caught.exception))
        bad_task = json.loads(json.dumps(good))
        bad_task["tasks"][0]["status"] = "finished"
        with self.assertRaises(plan.PlanError) as caught:
            plan.plan_from_dict(bad_task)
        self.assertIn("task.status 'finished' is not one of", str(caught.exception))
        bad_group = json.loads(json.dumps(good))
        bad_group["tasks"][0]["group"] = 7
        with self.assertRaises(plan.PlanError) as caught:
            plan.plan_from_dict(bad_group)
        self.assertIn("task.group must be a string or null", str(caught.exception))
        # ``reason`` arrived after the first plans were written: absent still loads, wrong type does not.
        older = json.loads(json.dumps(good))
        older["tasks"][0].pop("reason")
        self.assertIsNone(plan.plan_from_dict(older).tasks[0].reason)
        bad_reason = json.loads(json.dumps(good))
        bad_reason["tasks"][0]["reason"] = 7
        with self.assertRaises(plan.PlanError) as caught:
            plan.plan_from_dict(bad_reason)
        self.assertIn("task.reason must be a string or null", str(caught.exception))


class RefreshTests(PlanCase):
    """Every status rule of ``refresh``, one task each."""

    def build(self, *tasks: plan.Task, merge_required: bool = False) -> plan.Plan:
        return plan.Plan(
            v=1, project="repo", name="demo", repo=str(self.repo), base="master",
            merge_required=merge_required, tasks=list(tasks),
        )

    def task(self, slug: str, *, status: plan.Status = plan.Status.PENDING,
             blocked_by: tuple[str, ...] = ()) -> plan.Task:
        return plan.Task(slug=slug, brief="/tmp/b.md", role="impl", group=None,
                         blocked_by=blocked_by, status=status)

    def test_every_rule(self):
        self.verify_task("ok")
        head = self.add_branch("dn")
        self.write_done("dn", head)
        self.add_branch("br")
        self.write_state("st")
        self.write_state("pk", fix={"round": 4, "parked": True})
        self.add_branch("mg")
        self.merge_branch("mg")
        plan_obj = self.build(
            self.task("none"), self.task("st"), self.task("br"),
            self.task("dn"), self.task("ok"), self.task("pk"), self.task("mg"),
        )
        self.assertIs(plan.refresh(plan_obj, self.root), plan_obj)
        self.assertEqual(
            {task.slug: task.status.value for task in plan_obj.tasks},
            {
                "none": "pending",
                "st": "running",
                "br": "running",
                "dn": "done",
                "ok": "verified",
                "pk": "failed",
                "mg": "merged",
            },
        )

    def test_a_settled_status_is_never_downgraded_and_upgrades_to_merged(self):
        plan_obj = self.build(self.task("hand", status=plan.Status.VERIFIED), self.task("gone", status=plan.Status.MERGED))
        plan.refresh(plan_obj, self.root)
        self.assertEqual([task.status for task in plan_obj.tasks], [plan.Status.VERIFIED, plan.Status.MERGED])
        self.add_branch("hand")
        self.merge_branch("hand")
        plan.refresh(plan_obj, self.root)
        self.assertIs(plan_obj.tasks[0].status, plan.Status.MERGED)

    def test_ready_and_summary_count_the_graph(self):
        plan_obj = self.build(
            self.task("a", status=plan.Status.VERIFIED),
            self.task("b", blocked_by=("a",)),
            self.task("c", blocked_by=("b",)),
            self.task("d", status=plan.Status.FAILED),
        )
        self.assertEqual([task.slug for task in plan.ready(plan_obj)], ["b"])
        self.assertEqual(
            plan.summary(plan_obj),
            {"total": 4, "verified": 1, "running": 0, "ready": 1, "blocked": 1, "failed": 1},
        )
        plan_obj.merge_required = True
        self.assertEqual(plan.ready(plan_obj), [])
        self.assertEqual(plan.summary(plan_obj)["blocked"], 2)

    def test_a_recorded_spawn_failure_stays_failed(self):
        """Its leftover branch sits on the base sha, so the world would call it merged or running."""
        self.add_base_tip_branch("stuck")
        self.write_state("stuck", base="master", baseSha=git(self.repo, "rev-parse", "master"))
        task = self.task("stuck", status=plan.Status.FAILED)
        task.reason = "spawn failed (rc 4) after creating worktree/stuck"
        plan_obj = self.build(task, self.task("next", blocked_by=("stuck",)))
        plan.refresh(plan_obj, self.root)
        self.assertIs(plan_obj.tasks[0].status, plan.Status.FAILED)
        self.assertEqual(plan.ready(plan_obj), [])

    def test_a_limited_verify_result_is_done_not_verified(self):
        """No brief header: verify cannot vouch for the work, so the task is done, not verified."""
        head = self.add_branch("lim")
        self.write_done("lim", head)
        self.write_verify("lim", head, ok=False, limited=True)
        plan_obj = self.build(self.task("lim"))
        plan.refresh(plan_obj, self.root)
        self.assertIs(plan_obj.tasks[0].status, plan.Status.DONE)

    def test_a_merge_required_dependency_counts_once_it_is_merged(self):
        self.verify_task("a")
        plan_obj = self.build(self.task("a", blocked_by=()), self.task("b", blocked_by=("a",)), merge_required=True)
        plan.refresh(plan_obj, self.root)
        self.assertIs(plan_obj.tasks[0].status, plan.Status.VERIFIED)
        self.assertEqual(plan.ready(plan_obj), [])
        self.merge_branch("a")
        plan.refresh(plan_obj, self.root)
        self.assertIs(plan_obj.tasks[0].status, plan.Status.MERGED)
        self.assertEqual([task.slug for task in plan.ready(plan_obj)], ["b"])

    def test_a_branch_sitting_at_its_spawn_base_is_running_not_merged(self):
        """A fresh worker's branch is an ancestor of the base; that is not a merge."""
        base_sha = self.add_base_tip_branch("a")
        self.write_state("a", base="master", baseSha=base_sha)
        plan_obj = self.build(self.task("a"), self.task("b", blocked_by=("a",)))
        plan.refresh(plan_obj, self.root)
        self.assertIs(plan_obj.tasks[0].status, plan.Status.RUNNING)
        self.assertEqual(plan.ready(plan_obj), [])

    def test_a_merged_branch_whose_state_is_gone_is_merged(self):
        self.add_base_tip_branch("a")
        self.merge_branch("a")
        plan_obj = self.build(self.task("a"), self.task("b", blocked_by=("a",)))
        plan.refresh(plan_obj, self.root)
        self.assertIs(plan_obj.tasks[0].status, plan.Status.MERGED)
        self.assertEqual([task.slug for task in plan.ready(plan_obj)], ["b"])


class NextTests(PlanCase):
    def test_starts_only_a_then_b_and_c_once_a_is_verified(self):
        self.add_task("a")
        self.add_task("b", "--blocked-by", "a", "--group", "api")
        self.add_task("c", "--blocked-by", "a", "--group", "api")

        first = self.run_plan("next", "demo")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout, "started a (impl)\nwaiting b (after a)\nwaiting c (after a)\n")
        brief_a = str((self.briefs / "a.md").resolve())
        self.assertEqual(
            self.spawns(),
            [["--slug", "a", "--brief", brief_a, "--role", "impl", "--repo", str(self.repo),
              "--base", "master", "--next"]],
        )
        self.assertEqual(self.statuses(), {"a": "running", "b": "pending", "c": "pending"})

        second = self.run_plan("next", "demo")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(second.stdout, "waiting b (after a)\nwaiting c (after a)\nnothing ready; running: a\n")
        self.assertEqual(len(self.spawns()), 1)

        self.verify_task("a")
        third = self.run_plan("next", "demo")
        self.assertEqual(third.returncode, 0, third.stderr)
        self.assertEqual(third.stdout, "started b (impl, api)\nstarted c (impl, api)\n")
        started = self.spawns()[1:]
        self.assertEqual([argv[1] for argv in started], ["b", "c"])
        for argv in started:
            self.assertNotIn("--next", argv)
            self.assertEqual(argv[argv.index("--group") + 1], "api")
        self.assertEqual(self.statuses(), {"a": "verified", "b": "running", "c": "running"})

        for slug in ("b", "c"):
            self.add_branch(slug)
            self.merge_branch(slug)
        last = self.run_plan("next", "demo")
        self.assertEqual(last.returncode, 0, last.stderr)
        self.assertEqual(last.stdout, "plan complete: demo\n")
        self.assertEqual(len(self.spawns()), 3)

    def test_merge_required_waits_for_the_merge(self):
        self.add_task("a", "--merge-required")
        self.add_task("b", "--blocked-by", "a")
        self.assertEqual(self.store()["merge_required"], True)
        self.verify_task("a")

        waiting = self.run_plan("next", "demo")
        self.assertEqual(waiting.stdout, "waiting b (after a)\n")
        self.assertEqual(self.spawns(), [])

        self.merge_branch("a")
        started = self.run_plan("next", "demo")
        self.assertEqual(started.stdout, "started b (impl)\n")
        self.assertEqual([argv[1] for argv in self.spawns()], ["b"])

    def test_a_spawn_that_fails_after_creating_the_branch_is_failed_with_a_reason(self):
        """The branch it left would read as a fresh (or merged) worker forever: record the failure."""
        self.add_task("a")
        self.add_task("b", "--blocked-by", "a")
        reason = (
            "spawn failed (rc 4) after creating worktree/a;"
            " delete the branch or run plan.sh done demo a"
        )
        env = dict(self.env, LEAD_SPAWN_FAIL_AFTER="a")
        out = self.run_plan("next", "demo", env=env)
        self.assertEqual(out.returncode, 1)
        self.assertEqual(
            out.stdout,
            "spawn failed: a (rc 4); see output above\n"
            f"marked a failed: {reason}\n"
            "blocked: b waits on a, which failed; fix it or run plan.sh done demo a\n",
        )
        self.assertEqual(self.statuses(), {"a": "failed", "b": "pending"})
        self.assertEqual(self.store()["tasks"][0]["reason"], reason)

        # ls shows the reason, and a refresh never flips the task back to running.
        self.assertEqual(
            self.run_plan("ls", "demo").stdout,
            "demo: 0/2 verified, 0 running, 0 ready, 1 blocked, 1 failed\n"
            f"a  failed  role=impl group=- after=-  reason={reason}\n"
            "b  pending  role=impl group=- after=a\n",
        )
        again = self.run_plan("next", "demo")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(
            again.stdout, "blocked: b waits on a, which failed; fix it or run plan.sh done demo a\n"
        )
        self.assertEqual(self.statuses(), {"a": "failed", "b": "pending"})
        self.assertEqual(len(self.spawns()), 1)

    def test_a_worker_that_did_not_get_its_brief_is_running_not_failed(self):
        """spawn.sh exits 1 but the worktree and terminal exist: never advise deleting the branch."""
        self.add_task("a")
        self.add_task("b", "--blocked-by", "a")
        env = dict(self.env, LEAD_SPAWN_UNDELIVERED="a")
        out = self.run_plan("next", "demo", env=env)
        self.assertEqual(out.returncode, 1)
        brief = self.briefs / "a.md"
        self.assertEqual(
            out.stdout,
            "slug=a\n"
            "terminal=t-a\n"
            "started a (impl) without its brief\n"
            "the worktree and terminal exist, so the task stays running; deliver the brief with:\n"
            f"ERROR: a did not receive its brief (no turn started within 1 s);"
            f" run: tell.sh a --file {brief}\n"
            "waiting b (after a)\n",
        )
        self.assertNotIn("delete the branch", out.stdout)
        self.assertEqual(self.statuses(), {"a": "running", "b": "pending"})
        self.assertIsNone(self.store()["tasks"][0].get("reason"))

        # The next run neither respawns a nor calls it failed; b waits on it.
        again = self.run_plan("next", "demo")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(again.stdout, "waiting b (after a)\nnothing ready; running: a\n")
        self.assertEqual(len(self.spawns()), 1)
        self.assertEqual(self.statuses(), {"a": "running", "b": "pending"})

    def test_a_failed_spawn_leaves_the_task_pending_and_exits_1(self):
        self.add_task("a")
        env = dict(self.env, LEAD_SPAWN_FAIL="a")
        out = self.run_plan("next", "demo", env=env)
        self.assertEqual(out.returncode, 1)
        self.assertEqual(out.stdout, "spawn failed: a (rc 3); see output above\n")
        self.assertEqual(self.statuses(), {"a": "pending"})
        self.assertEqual(self.spawns(), [])

    def test_a_fresh_spawn_is_running_and_its_dependents_stay_pending(self):
        """Regression: spawn.sh already creates ``worktree/a`` at the base sha, which is
        an ancestor of the base — a spawned worker must not read as merged."""
        self.add_task("a")
        self.add_task("b", "--blocked-by", "a")
        self.add_task("c", "--blocked-by", "a")

        first = self.run_plan("next", "demo")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(self.statuses(), {"a": "running", "b": "pending", "c": "pending"})

        second = self.run_plan("next", "demo")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(second.stdout, "waiting b (after a)\nwaiting c (after a)\nnothing ready; running: a\n")
        self.assertEqual(self.statuses(), {"a": "running", "b": "pending", "c": "pending"})
        self.assertEqual([argv[1] for argv in self.spawns()], ["a"])

    def test_a_really_merged_task_whose_state_is_gone_counts_as_merged(self):
        self.add_task("a")
        self.add_task("b", "--blocked-by", "a")
        self.assertEqual(self.run_plan("next", "demo").returncode, 0)
        self.add_branch("a")
        self.merge_branch("a")
        (self.root / "a.json").unlink()  # close.sh removed the state of the merged worker

        out = self.run_plan("next", "demo")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout, "started b (impl)\n")
        self.assertEqual(self.statuses(), {"a": "merged", "b": "running"})

    def test_a_hanging_spawn_times_out_and_leaves_the_task_pending(self):
        self.add_task("a")
        env = dict(self.env, LEAD_SPAWN_SLEEP="a", LEAD_PLAN_SPAWN_TIMEOUT="1")
        out = self.run_plan("next", "demo", env=env)
        self.assertEqual(out.returncode, 1)
        self.assertEqual(out.stdout, "spawn failed: a (timed out after 1 s)\n")
        self.assertEqual(self.statuses(), {"a": "pending"})
        self.assertEqual(self.spawns(), [])

    def test_a_task_waiting_on_a_failed_dependency_says_so(self):
        self.add_task("a")
        self.add_task("b", "--blocked-by", "a")
        self.write_state("a", fix={"round": 4, "parked": True})
        out = self.run_plan("next", "demo")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(
            out.stdout, "blocked: b waits on a, which failed; fix it or run plan.sh done demo a\n"
        )
        self.assertEqual(self.statuses(), {"a": "failed", "b": "pending"})

    def test_dry_run_starts_and_saves_nothing(self):
        self.add_task("a")
        out = self.run_plan("next", "demo", "--dry-run")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout, "would start a\n")
        self.assertEqual(self.spawns(), [])
        self.assertEqual(self.statuses(), {"a": "pending"})


class LsTests(PlanCase):
    def test_one_line_per_plan_and_one_line_per_task(self):
        self.add_task("a")
        self.add_task("b", "--blocked-by", "a")

        plans = self.run_plan("ls")
        self.assertEqual(plans.returncode, 0, plans.stderr)
        self.assertEqual(plans.stdout, "demo: 0/2 verified, 0 running, 1 ready, 1 blocked, 0 failed\n")

        tasks = self.run_plan("ls", "demo")
        self.assertEqual(tasks.returncode, 0, tasks.stderr)
        self.assertEqual(
            tasks.stdout,
            "demo: 0/2 verified, 0 running, 1 ready, 1 blocked, 0 failed\n"
            "a  pending  role=impl group=- after=-\n"
            "b  pending  role=impl group=- after=a\n",
        )

        data = json.loads(self.run_plan("ls", "demo", "--json").stdout)
        self.assertEqual([task["slug"] for task in data["tasks"]], ["a", "b"])
        self.assertEqual(data["tasks"][0]["status"], "pending")

    def test_ls_shows_the_world_not_the_file(self):
        self.add_task("a")
        self.write_state("a")
        self.assertEqual(
            self.run_plan("ls", "demo").stdout,
            "demo: 0/1 verified, 1 running, 0 ready, 0 blocked, 0 failed\na  running  role=impl group=- after=-\n",
        )

    def test_no_plans_yet_is_no_output(self):
        out = self.run_plan("ls")
        self.assertEqual((out.returncode, out.stdout), (0, ""))

    def test_ls_refreshes_in_memory_and_locks_and_saves_nothing(self):
        self.add_task("a")
        self.write_state("a")
        before = self.plan_file().read_bytes()
        lock = Path(str(self.plan_file()) + ".lock")
        lock_before = lock.stat().st_mtime_ns
        out = self.run_plan("ls", "demo")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout, "demo: 0/1 verified, 1 running, 0 ready, 0 blocked, 0 failed\na  running  role=impl group=- after=-\n")
        self.assertEqual(self.statuses(), {"a": "pending"})  # nothing was saved
        self.assertEqual(self.plan_file().read_bytes(), before)
        self.assertEqual(lock.stat().st_mtime_ns, lock_before)  # not even locked

    def test_the_summary_line_format_is_pinned(self):
        self.add_task("a")
        self.add_task("b", "--blocked-by", "a")
        self.add_task("c", "--blocked-by", "b")
        self.run_plan("done", "demo", "a")
        self.write_state("b")
        self.assertEqual(
            self.run_plan("ls").stdout,
            "demo: 1/3 verified, 1 running, 0 ready, 1 blocked, 0 failed\n",
        )

    def test_a_broken_plan_file_is_one_line_and_the_others_still_print(self):
        self.add_task("a")
        broken = self.plan_dir() / "rotten.json"
        broken.write_text(json.dumps({"v": 1, "nonsense": True}))
        out = self.run_plan("ls")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout, "demo: 0/1 verified, 0 running, 1 ready, 0 blocked, 0 failed\n")
        self.assertEqual(len(out.stderr.splitlines()), 1)
        self.assertTrue(out.stderr.startswith(f"{broken}: "))
        self.assertIn("unknown field(s) nonsense", out.stderr)

        self.plan_file().unlink()
        all_bad = self.run_plan("ls")
        self.assertEqual(all_bad.returncode, 1)
        self.assertEqual(all_bad.stdout, "")
        self.assertTrue(all_bad.stderr.startswith(f"{broken}: "))

    def test_a_missing_plan_is_one_line(self):
        out = self.run_plan("ls", "nope")
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stderr, "no plan 'nope'; create it with plan.sh add nope --slug S --brief FILE\n")


class DoneTests(PlanCase):
    def test_done_marks_a_task_verified_by_hand_and_prints_the_summary(self):
        self.add_task("a")
        self.add_task("b", "--blocked-by", "a")
        out = self.run_plan("done", "demo", "a")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout, "demo: 1/2 verified, 0 running, 1 ready, 0 blocked, 0 failed\n")
        self.assertEqual(self.statuses(), {"a": "verified", "b": "pending"})
        self.assertEqual(self.run_plan("ls", "demo").stdout.splitlines()[1], "a  verified  role=impl group=- after=-")

    def test_done_clears_a_recorded_spawn_failure(self):
        """``plan.sh done`` is the documented escape hatch out of a recorded spawn failure."""
        self.add_task("a")
        self.add_task("b", "--blocked-by", "a")
        env = dict(self.env, LEAD_SPAWN_FAIL_AFTER="a")
        self.assertEqual(self.run_plan("next", "demo", env=env).returncode, 1)
        self.assertEqual(self.statuses(), {"a": "failed", "b": "pending"})

        out = self.run_plan("done", "demo", "a")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout, "demo: 1/2 verified, 0 running, 1 ready, 0 blocked, 0 failed\n")
        self.assertIsNone(self.store()["tasks"][0]["reason"])
        self.assertEqual(self.run_plan("ls", "demo").stdout.splitlines()[1], "a  verified  role=impl group=- after=-")

    def test_an_unknown_task_is_one_line(self):
        self.add_task("a")
        out = self.run_plan("done", "demo", "zzz")
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stderr, "no task 'zzz' in plan demo; plan.sh ls demo\n")


class SchemaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.schema = json.loads((SCHEMAS / "plan.v1.json").read_text(encoding="utf-8"))
        self.plan_fields = [field.name for field in dataclasses.fields(plan.Plan)]
        self.task_fields = [field.name for field in dataclasses.fields(plan.Task)]
        self.task_schema = self.schema["properties"]["tasks"]["items"]

    def test_properties_match_the_dataclasses(self):
        self.assertEqual(list(self.schema["properties"]), self.plan_fields)
        self.assertEqual(self.schema["required"], self.plan_fields)
        self.assertIs(self.schema["additionalProperties"], False)
        self.assertEqual(self.schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertEqual(list(self.task_schema["properties"]), self.task_fields)
        # ``reason`` is optional so plans written before it existed still load.
        self.assertEqual(self.task_schema["required"], [f for f in self.task_fields if f != "reason"])
        self.assertEqual(self.task_schema["properties"]["reason"]["type"], ["string", "null"])
        self.assertIs(self.task_schema["additionalProperties"], False)

    def test_the_code_and_the_schema_agree_on_the_limits(self):
        properties = self.schema["properties"]
        self.assertEqual(properties["v"], {"const": plan.VERSION})
        self.assertEqual(properties["name"]["pattern"], plan.NAME_RE.pattern)
        self.assertEqual(properties["tasks"]["items"]["properties"]["slug"]["pattern"], _slug_pattern())
        self.assertEqual(self.task_schema["properties"]["status"]["enum"], [item.value for item in plan.Status])
        self.assertIn("null", self.task_schema["properties"]["group"]["type"])


def _slug_pattern() -> str:
    """The slug regex both the schema and ``plan.validate`` use (events is the one source)."""
    import events

    return events.SLUG_RE.pattern


if __name__ == "__main__":
    unittest.main()
