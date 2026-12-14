#!/usr/bin/env python3
"""Plans with dependencies (``plan.sh``): start ``A``, then ``B`` and ``C`` when ``A`` is verified.

One plan is one JSON file per project,
``${LEAD_PLANS_DIR:-~/.pi/agent/state/plans}/<project>/<plan>.json`` (schema
``../schemas/plan.v1.json``). It lists tasks with their brief, role, group and
``blocked_by``; ``plan.sh next`` recomputes every status from the world (worker state
file, done marker, verify result, branch merged into the base branch) and spawns the
tasks whose dependencies are all ``verified`` or ``merged`` (``merged`` only when the
plan sets ``merge_required``).

Statuses are derived, never typed by hand: ``pending running done verified merged
failed``. ``verified`` and ``merged`` are sticky — a task the lead marked done by hand
(``plan.sh done``) or one whose branch was merged stays that way after a refresh, even
when its state file and branch are gone (``close.sh`` removes both). A spawn that failed
after it had already created ``worktree/<slug>`` is recorded as ``failed`` with a
``reason``, and stays failed: the branch it left at the base sha would otherwise read as a
fresh worker or as merged, and its dependents would start on stale work. For the same
reason ``add`` refuses a slug whose ``worktree/<slug>`` branch already exists.

Every mutating command (``add``, ``next``, ``done``) holds a ``flock`` on
``<plan>.json.lock`` and saves atomically (tempfile + ``os.replace``), so two
``plan.sh next`` runs never start a task twice. ``ls`` only reads: it recomputes the
statuses in memory and writes nothing, so looking at a plan never changes it.
``next`` spawns under the plan lock, so every spawn is bounded by
``LEAD_PLAN_SPAWN_TIMEOUT`` seconds (default 600): a spawn that hangs is a failed spawn.

CLI: ``plan.py add PLAN --slug S --brief FILE [--role R] [--group G] [--blocked-by a,b]
[--repo ROOT] [--base BRANCH] [--merge-required] | ls [PLAN] [--json] |
next PLAN [--dry-run] | done PLAN SLUG``
"""
from __future__ import annotations

import argparse
import dataclasses
import enum
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Final

sys.path.insert(0, str(Path(__file__).resolve().parent))
import events  # noqa: E402
import statepath  # noqa: E402
import verify  # noqa: E402

try:  # the project name is the ledger's project name: one spelling per concept
    import ledger  # noqa: E402
except ImportError:  # pragma: no cover - ledger.py ships in this same directory
    ledger = None  # type: ignore[assignment]

VERSION: Final = 1
NAME_RE: Final = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
PROJECT_RE: Final = re.compile(r"[^A-Za-z0-9_.-]")
ROLE_MAX: Final = 32
SPAWN_SH: Final = Path(__file__).resolve().parent.parent / "scripts" / "spawn.sh"
SPAWN_TIMEOUT: Final = 600.0
HELP: Final = """usage: plan.sh <command> ...

Commands:
  add PLAN --slug S --brief FILE [--role R] [--group G] [--blocked-by a,b]
            [--repo ROOT] [--base BRANCH] [--merge-required]
  ls [PLAN] [--json]           plans of this project, or one plan's tasks
  next PLAN [--dry-run]        start every task whose dependencies are done
  done PLAN SLUG               mark a task verified by hand"""


class PlanError(ValueError):
    """One-line reason that names the fix."""


class UsageError(Exception):
    """One-line argument mistake; the CLI exits 2."""


class Status(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    VERIFIED = "verified"
    MERGED = "merged"
    FAILED = "failed"


SETTLED: Final[frozenset[Status]] = frozenset({Status.VERIFIED, Status.MERGED})


@dataclasses.dataclass
class Task:
    slug: str
    brief: str
    role: str
    group: str | None
    blocked_by: tuple[str, ...]
    status: Status
    reason: str | None = None


@dataclasses.dataclass
class Plan:
    v: int
    project: str
    name: str
    repo: str
    base: str
    merge_required: bool
    tasks: list[Task]


TASK_FIELDS: Final[tuple[str, ...]] = tuple(field.name for field in dataclasses.fields(Task))
PLAN_FIELDS: Final[tuple[str, ...]] = tuple(field.name for field in dataclasses.fields(Plan))


# --- (de)serialisation --------------------------------------------------------


def task_to_dict(task: Task) -> dict[str, object]:
    """JSON-ready task: ``blocked_by`` as a list, ``status`` as its value."""
    return {
        "slug": task.slug,
        "brief": task.brief,
        "role": task.role,
        "group": task.group,
        "blocked_by": list(task.blocked_by),
        "status": task.status.value,
        "reason": task.reason,
    }


def to_dict(plan: Plan) -> dict[str, object]:
    """JSON-ready plan (``../schemas/plan.v1.json``)."""
    return {
        "v": plan.v,
        "project": plan.project,
        "name": plan.name,
        "repo": plan.repo,
        "base": plan.base,
        "merge_required": plan.merge_required,
        "tasks": [task_to_dict(task) for task in plan.tasks],
    }


def _strict(
    raw: object, fields: tuple[str, ...], what: str, optional: tuple[str, ...] = ()
) -> Mapping[str, object]:
    if not isinstance(raw, Mapping):
        raise PlanError(f"plan: {what} must be a JSON object; rewrite the file with plan.sh add")
    unknown = sorted(str(key) for key in raw if key not in fields)
    if unknown:
        raise PlanError(f"plan: {what} has unknown field(s) {', '.join(unknown)}; allowed: {', '.join(fields)}")
    missing = [name for name in fields if name not in raw and name not in optional]
    if missing:
        raise PlanError(f"plan: {what} is missing field(s) {', '.join(missing)}; rewrite the file with plan.sh add")
    return raw


def _text(raw: Mapping[str, object], name: str, what: str) -> str:
    value = raw[name]
    if not isinstance(value, str):
        raise PlanError(f"plan: {what}.{name} must be a string; fix the plan file")
    return value


def _flag(raw: Mapping[str, object], name: str, what: str) -> bool:
    value = raw[name]
    if not isinstance(value, bool):
        raise PlanError(f"plan: {what}.{name} must be true or false; fix the plan file")
    return value


def _strings(raw: Mapping[str, object], name: str, what: str) -> tuple[str, ...]:
    value = raw[name]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise PlanError(f"plan: {what}.{name} must be a list of slugs; fix the plan file")
    return tuple(value)


def task_from_dict(raw: object) -> Task:
    """Strict task reader: unknown, missing or wrongly typed fields raise ``PlanError``."""
    # ``reason`` is optional: plans written before it existed still load, and ``save`` adds it.
    data = _strict(raw, TASK_FIELDS, "task", optional=("reason",))
    group = data["group"]
    if group is not None and not isinstance(group, str):
        raise PlanError("plan: task.group must be a string or null; use --group G or leave it out")
    reason = data.get("reason")
    if reason is not None and not isinstance(reason, str):
        raise PlanError("plan: task.reason must be a string or null; fix the plan file")
    status_text = _text(data, "status", "task")
    try:
        status = Status(status_text)
    except ValueError:
        known = ", ".join(item.value for item in Status)
        raise PlanError(f"plan: task.status '{status_text}' is not one of {known}; fix the plan file") from None
    return Task(
        slug=_text(data, "slug", "task"),
        brief=_text(data, "brief", "task"),
        role=_text(data, "role", "task"),
        group=group,
        blocked_by=_strings(data, "blocked_by", "task"),
        status=status,
        reason=reason,
    )


def plan_from_dict(raw: object) -> Plan:
    """Strict plan reader; ``validate`` runs the semantic checks on top."""
    data = _strict(raw, PLAN_FIELDS, "plan")
    version = data["v"]
    if isinstance(version, bool) or not isinstance(version, int) or version != VERSION:
        raise PlanError(f"plan: v must be {VERSION}; this file was written by another version, add it again")
    tasks_raw = data["tasks"]
    if not isinstance(tasks_raw, list):
        raise PlanError("plan: tasks must be a list; fix the plan file")
    return Plan(
        v=VERSION,
        project=_text(data, "project", "plan"),
        name=_text(data, "name", "plan"),
        repo=_text(data, "repo", "plan"),
        base=_text(data, "base", "plan"),
        merge_required=_flag(data, "merge_required", "plan"),
        tasks=[task_from_dict(item) for item in tasks_raw],
    )


# --- validation ---------------------------------------------------------------


def _find_cycle(by_slug: Mapping[str, Task]) -> list[str] | None:
    """First dependency cycle as a slug path, e.g. ``['a', 'b', 'a']``."""
    state: dict[str, int] = {}
    stack: list[str] = []

    def visit(slug: str) -> list[str] | None:
        state[slug] = 1
        stack.append(slug)
        for dep in by_slug[slug].blocked_by:
            if dep not in by_slug:
                continue
            if state.get(dep) == 1:
                return stack[stack.index(dep):] + [dep]
            if not state.get(dep):
                found = visit(dep)
                if found:
                    return found
        stack.pop()
        state[slug] = 2
        return None

    for slug in by_slug:
        if not state.get(slug):
            found = visit(slug)
            if found:
                return found
    return None


def validate(plan: Plan) -> None:
    """Semantic checks; every failure is one line that names the fix."""
    if plan.v != VERSION:
        raise PlanError(f"plan: v must be {VERSION}; this file was written by another version, add it again")
    if not NAME_RE.match(plan.name):
        raise PlanError(
            f"plan: invalid plan name '{plan.name}'; lowercase a-z0-9_-, start with a letter or digit, max 32 chars"
        )
    if not plan.project.strip():
        raise PlanError("plan: project is empty; name the plan after its repository directory")
    if not plan.repo.strip():
        raise PlanError("plan: repo is empty; pass --repo ROOT to plan.sh add")
    if not plan.base.strip():
        raise PlanError("plan: base branch is empty; pass --base BRANCH to plan.sh add")
    seen: set[str] = set()
    for task in plan.tasks:
        if not events.SLUG_RE.match(task.slug) or len(task.slug) > events.LIMITS["slug"]:
            raise PlanError(
                f"plan: invalid task slug '{task.slug}'; kebab-case a-z0-9,"
                f" max {events.LIMITS['slug']} chars"
            )
        if task.slug in seen:
            raise PlanError(f"plan: duplicate task slug '{task.slug}'; each task needs its own slug")
        seen.add(task.slug)
        if not task.role.strip() or len(task.role) > ROLE_MAX:
            raise PlanError(f"plan: task {task.slug} has an invalid role; pass --role R (impl)")
        if task.group is not None and (
            not events.GROUP_RE.match(task.group) or len(task.group) > events.LIMITS["group"]
        ):
            raise PlanError(
                f"plan: task {task.slug} has an invalid group '{task.group}';"
                f" lowercase a-z0-9_-, max {events.LIMITS['group']} chars"
            )
        if not task.brief.strip():
            raise PlanError(f"plan: task {task.slug} has no brief path; pass --brief FILE")
    by_slug = {task.slug: task for task in plan.tasks}
    for task in plan.tasks:
        for dep in task.blocked_by:
            if dep == task.slug:
                raise PlanError(f"plan: task {task.slug} is blocked by itself; remove it from blocked_by")
            if dep not in by_slug:
                raise PlanError(
                    f"plan: task {task.slug} is blocked by unknown task '{dep}';"
                    " add tasks in dependency order (the dependency first)"
                )
    cycle = _find_cycle(by_slug)
    if cycle is not None:
        raise PlanError(f"plan: cycle {' -> '.join(cycle)}; remove one blocked_by")


# --- files and locking --------------------------------------------------------


def plans_dir() -> Path:
    raw = os.environ.get("LEAD_PLANS_DIR")
    return Path(raw).expanduser() if raw else Path.home() / ".pi/agent/state/plans"


def plan_path(project: str, name: str) -> Path:
    return plans_dir() / project / f"{name}.json"


def load(path: Path) -> Plan:
    """Read and validate one plan file; a broken file is one line, never a traceback."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise PlanError(f"no plan at {path}; create it with plan.sh add") from None
    except OSError as err:
        raise PlanError(f"cannot read plan {path}: {err.strerror}; check the path") from None
    except ValueError:
        raise PlanError(f"plan {path} is not valid JSON; rewrite it with plan.sh add") from None
    plan = plan_from_dict(raw)
    validate(plan)
    return plan


def save(path: Path, plan: Plan) -> Path:
    """Atomic save: tempfile in the same directory, fsync, ``os.replace``."""
    target = Path(path)
    statepath.guard_write(target)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = json.dumps(to_dict(plan), separators=(",", ":"), ensure_ascii=False) + "\n"
    handle_fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(target.parent))
    try:
        with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, target)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return target


@contextmanager
def locked(path: Path) -> Iterator[None]:
    """Exclusive flock on ``<plan>.json.lock``; every mutating command holds it."""
    lock_file = Path(str(path) + ".lock")
    statepath.guard_write(lock_file)
    lock_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with lock_file.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


# --- the world: git and worker state ------------------------------------------


def branch_of(slug: str) -> str:
    return f"worktree/{slug}"


def _git(repo: str, *args: str) -> subprocess.CompletedProcess[str] | None:
    """One git command in ``repo``; None when git is missing or the path is not a repo."""
    try:
        return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None


def branch_head(repo: str, slug: str) -> str | None:
    """HEAD commit of ``worktree/<slug>``, or None when the branch does not exist."""
    done = _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch_of(slug)}")
    if done is None or done.returncode != 0:
        return None
    head = done.stdout.strip()
    return head or None


def is_merged(repo: str, slug: str, base: str) -> bool:
    """True when ``worktree/<slug>`` is an ancestor of the base branch."""
    done = _git(repo, "merge-base", "--is-ancestor", f"refs/heads/{branch_of(slug)}", base)
    return done is not None and done.returncode == 0


def done_marker(root: Path, slug: str) -> Path:
    return Path(root) / "done" / f"{slug}.json"


def _has_done_marker(root: Path, slug: str) -> bool:
    path = done_marker(root, slug)
    return path.is_file() and not path.is_symlink()


def is_parked(state: Mapping[str, object]) -> bool:
    """A fix loop that gave up (``fix.parked``) has failed, not finished."""
    fix = state.get("fix")
    return isinstance(fix, Mapping) and fix.get("parked") is True


def _branch_moved(root: Path, task: Task, head: str, state: Mapping[str, object]) -> bool:
    """True when the branch left the sha it was spawned from, or its worker is finished.

    ``spawn.sh`` creates ``worktree/<slug>`` at the base sha, so a branch that is merely
    an ancestor of the base is a fresh worker, not a merge; its dependents must wait.
    A worker counts as finished once the done marker exists, or once ``close.sh`` removed
    the state file (a merge is only ever reported for a branch that has no state left).
    """
    if _has_done_marker(root, task.slug) or not state:
        return True
    base_sha = state.get("baseSha")
    return isinstance(base_sha, str) and base_sha != head


HeadLookup = Callable[[str], "str | None"]
MergedLookup = Callable[[str], bool]


def _derive(
    plan: Plan,
    task: Task,
    root: Path,
    head_of: HeadLookup | None = None,
    merged_of: MergedLookup | None = None,
) -> Status:
    """The status the world reports for one task; settled statuses never go backwards.

    ``head_of`` and ``merged_of`` replace the two git calls per task with lookups the caller
    already batched (``where.py`` does, off the main thread); without them each task asks git.
    A missing branch head is ``None``: the branch does not exist.
    """
    head = head_of(task.slug) if head_of is not None else branch_head(plan.repo, task.slug)
    state = events.load_state(root, task.slug)
    merged = (
        head is not None
        and (merged_of(task.slug) if merged_of is not None else is_merged(plan.repo, task.slug, plan.base))
        and _branch_moved(root, task, head, state)
    )
    if task.status in SETTLED:
        # A hand-verified task that is now merged becomes merged: merge_required plans need it.
        return Status.MERGED if merged else task.status
    if task.status is Status.FAILED and task.reason:
        # A recorded spawn failure beats the world: the branch that spawn left behind sits on the
        # base sha, so it would read as merged (or as a running worker) on every later refresh.
        return Status.FAILED
    if merged:
        return Status.MERGED
    if is_parked(state):
        return Status.FAILED
    if _has_done_marker(root, task.slug):
        return Status.VERIFIED if verify.status(root, task.slug, head) == "verified" else Status.DONE
    if state or head is not None:
        return Status.RUNNING
    return Status.PENDING


def refresh(
    plan: Plan,
    root: Path,
    *,
    head_of: HeadLookup | None = None,
    merged_of: MergedLookup | None = None,
) -> Plan:
    """Recompute every task status from the world (worker state, done marker, verify, git)."""
    state_root = Path(root)
    for task in plan.tasks:
        task.status = _derive(plan, task, state_root, head_of, merged_of)
    return plan


# --- the graph ----------------------------------------------------------------


def _dep_satisfied(status: Status, merge_required: bool) -> bool:
    if status is Status.MERGED:
        return True
    return status is Status.VERIFIED and not merge_required


def ready(plan: Plan) -> list[Task]:
    """Pending tasks whose every dependency is ``verified`` (or ``merged``)."""
    by_slug = {task.slug: task for task in plan.tasks}
    ready_tasks: list[Task] = []
    for task in plan.tasks:
        if task.status is not Status.PENDING:
            continue
        deps = [by_slug[dep] for dep in task.blocked_by if dep in by_slug]
        if all(_dep_satisfied(dep.status, plan.merge_required) for dep in deps):
            ready_tasks.append(task)
    return ready_tasks


def summary(plan: Plan) -> dict[str, int]:
    """Counts for one plan; ``verified`` includes merged, ``blocked`` is pending and not ready."""
    ready_slugs = {task.slug for task in ready(plan)}
    counts: dict[str, int] = {
        "total": len(plan.tasks),
        "verified": 0,
        "running": 0,
        "ready": len(ready_slugs),
        "blocked": 0,
        "failed": 0,
    }
    for task in plan.tasks:
        if task.status in SETTLED:
            counts["verified"] += 1
        elif task.status is Status.RUNNING:
            counts["running"] += 1
        elif task.status is Status.FAILED:
            counts["failed"] += 1
        elif task.status is Status.PENDING and task.slug not in ready_slugs:
            counts["blocked"] += 1
    return counts


def summary_line(name: str, plan: Plan) -> str:
    counts = summary(plan)
    return (
        f"{name}: {counts['verified']}/{counts['total']} verified, {counts['running']} running,"
        f" {counts['ready']} ready, {counts['blocked']} blocked, {counts['failed']} failed"
    )


# --- project and plan names ---------------------------------------------------


def project_name(cwd: Path | None = None) -> str:
    """The main worktree's directory name (the ledger's project rule)."""
    if ledger is not None:
        return ledger.git_repo_basename(cwd)
    cwd = cwd or Path.cwd()
    done = _git(str(cwd), "rev-parse", "--path-format=absolute", "--git-common-dir")
    if done is None or done.returncode != 0:
        return cwd.name
    common = Path(done.stdout.strip())
    return (common.parent if common.name == ".git" else common).name


def project_dir(project: str) -> str:
    """Sanitised project directory name; never ``.`` or ``..``."""
    cleaned = PROJECT_RE.sub("_", project)
    if not cleaned or cleaned in (".", ".."):
        raise UsageError(f"invalid project name '{project}'; use the main repository's directory name")
    return cleaned


def resolve_plan(arg: str) -> tuple[str, str, Path]:
    """``name`` (this project) or ``project/name`` → (project, name, plan path)."""
    project, sep, name = arg.rpartition("/")
    if not sep:
        project, name = project_name(), arg
    if not NAME_RE.match(name):
        raise UsageError(
            f"invalid plan name '{name}'; lowercase a-z0-9_-, start with a letter or digit, max 32 chars"
        )
    cleaned = project_dir(project)
    return cleaned, name, plan_path(cleaned, name)


# --- the commands -------------------------------------------------------------


def _git_toplevel() -> str:
    done = _git(str(Path.cwd()), "rev-parse", "--show-toplevel")
    top = done.stdout.strip() if done is not None and done.returncode == 0 else ""
    if not top:
        raise UsageError("not inside a git repository; pass --repo ROOT to plan.sh add")
    return top


def _current_branch(repo: str) -> str:
    done = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    branch = done.stdout.strip() if done is not None and done.returncode == 0 else ""
    if not branch or branch == "HEAD":
        raise UsageError(f"no branch checked out in {repo}; pass --base BRANCH to plan.sh add")
    return branch


def _deps(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return ()
    deps: list[str] = []
    for part in raw.split(","):
        slug = part.strip()
        if not slug:
            continue
        if not events.SLUG_RE.match(slug) or len(slug) > events.LIMITS["slug"]:
            raise UsageError(f"invalid dependency slug '{slug}'; kebab-case a-z0-9, max {events.LIMITS['slug']} chars")
        deps.append(slug)
    return tuple(deps)


def cmd_add(args: argparse.Namespace) -> int:
    project, name, path = resolve_plan(args.plan)
    brief = Path(args.brief).expanduser()
    if not brief.is_file():
        raise UsageError(f"brief file not found: {brief}; write the brief first")
    deps = _deps(args.blocked_by)
    with locked(path):
        if path.is_file():
            plan = load(path)
            if args.repo and Path(args.repo).resolve() != Path(plan.repo).resolve():
                raise UsageError(f"plan {name} already uses repo {plan.repo}; start a new plan or edit the file")
            if args.base and args.base != plan.base:
                raise UsageError(f"plan {name} already uses base {plan.base}; start a new plan or edit the file")
            if args.merge_required:
                plan.merge_required = True
        else:
            repo = str(Path(args.repo).expanduser().resolve()) if args.repo else _git_toplevel()
            base = args.base or _current_branch(repo)
            plan = Plan(
                v=VERSION,
                project=project,
                name=name,
                repo=repo,
                base=base,
                merge_required=bool(args.merge_required),
                tasks=[],
            )
        # The same rule spawn.sh enforces, checked before the task exists: a leftover
        # ``worktree/<slug>`` would be reused by the worker and its branch would read as done.
        if branch_head(plan.repo, args.slug) is not None:
            raise PlanError(
                f"error: branch {branch_of(args.slug)} already exists in {plan.repo};"
                " pick a new slug or delete the old branch"
            )
        plan.tasks.append(
            Task(
                slug=args.slug,
                brief=str(brief.resolve()),
                role=args.role,
                group=args.group,
                blocked_by=deps,
                status=Status.PENDING,
            )
        )
        validate(plan)
        save(path, plan)
    print(f"added {args.slug} to {name} ({len(plan.tasks)} tasks)")
    return 0


def _task_line(task: Task) -> str:
    group = task.group if task.group else "-"
    after = ",".join(task.blocked_by) if task.blocked_by else "-"
    line = f"{task.slug}  {task.status.value}  role={task.role} group={group} after={after}"
    if task.reason:
        line += f"  reason={task.reason}"
    return line


def _loaded(path: Path) -> Plan:
    """Read one plan and recompute its statuses in memory (no lock, no save)."""
    return refresh(load(path), events.state_dir())


def cmd_ls(args: argparse.Namespace) -> int:
    if args.plan:
        _project, name, path = resolve_plan(args.plan)
        if not path.is_file():
            raise UsageError(f"no plan '{name}'; create it with plan.sh add {name} --slug S --brief FILE")
        plan = _loaded(path)
        if args.json:
            print(json.dumps(to_dict(plan), indent=2, ensure_ascii=False))
        else:
            print(summary_line(name, plan))
            for task in plan.tasks:
                print(_task_line(task))
        return 0
    directory = plans_dir() / project_dir(project_name())
    refreshed: list[Plan] = []
    failures: list[str] = []
    for path in sorted(directory.glob("*.json")):
        try:
            refreshed.append(_loaded(path))
        except PlanError as err:
            failures.append(f"{path}: {err}")
    if args.json:
        print(json.dumps({plan.name: summary(plan) for plan in refreshed}, indent=2, ensure_ascii=False))
    else:
        for plan in refreshed:
            print(summary_line(plan.name, plan))
    for line in failures:
        print(line, file=sys.stderr)
    # A broken plan must not hide the others; exit 1 only when nothing could be listed.
    return 1 if failures and not refreshed else 0


def spawn_timeout() -> float:
    """Seconds a single spawn may take (``LEAD_PLAN_SPAWN_TIMEOUT``, default 600)."""
    raw = os.environ.get("LEAD_PLAN_SPAWN_TIMEOUT")
    if not raw:
        return SPAWN_TIMEOUT
    try:
        value = float(raw)
    except ValueError:
        raise UsageError(
            f"LEAD_PLAN_SPAWN_TIMEOUT '{raw}' is not a number of seconds; unset it or pass an integer"
        ) from None
    if not value > 0:
        raise UsageError(f"LEAD_PLAN_SPAWN_TIMEOUT must be greater than 0; got '{raw}'")
    return value


def _seconds(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)


def _spawn_cmd(plan: Plan, task: Task, wakes_lead: bool) -> list[str]:
    spawn = os.environ.get("LEAD_SPAWN_SH") or str(SPAWN_SH)
    cmd = [
        spawn,
        "--slug",
        task.slug,
        "--brief",
        task.brief,
        "--role",
        task.role,
        "--repo",
        plan.repo,
        "--base",
        plan.base,
    ]
    if task.group:
        cmd += ["--group", task.group]
    if wakes_lead:
        cmd.append("--next")
    return cmd


def _started_label(task: Task) -> str:
    return f"{task.role}, {task.group}" if task.group else task.role


def _echo_spawn(done: subprocess.CompletedProcess[str] | None, skip: str | None = None) -> None:
    """spawn.sh's own output, reprinted as if it had inherited the terminal.

    The spawn is captured so its last line can be read: a failed delivery still created the
    worktree and the terminal, and that ERROR line carries the fix. ``skip`` drops the one line the
    caller prints itself, so the fix is never shown twice.
    """
    if done is None:
        return
    out = [line for line in (done.stdout or "").splitlines() if line != skip]
    if out:
        print("\n".join(out))
    if done.stderr:
        print(done.stderr, end="" if done.stderr.endswith("\n") else "\n", file=sys.stderr)


def undelivered_brief(done: subprocess.CompletedProcess[str] | None) -> str | None:
    """The spawn.sh line that says the brief never reached the worker, or None.

    That exit 1 is not a failed spawn: the worktree, the branch and the terminal exist and the
    worker is sitting at its start screen, so the task is spawned and needs one ``tell.sh`` call.
    Calling it failed would advise deleting a branch a live worker is using.
    """
    if done is None:
        return None
    for line in (done.stdout or "").splitlines():
        if line.startswith("ERROR: ") and "did not receive its brief" in line:
            return line
    return None


def _spawn_failure(done: subprocess.CompletedProcess[str] | None, limit: float) -> str | None:
    """Why one spawn call failed, or None when it succeeded (``None`` done means it timed out)."""
    if done is None:
        return f"timed out after {_seconds(limit)} s"
    return f"rc {done.returncode}" if done.returncode != 0 else None


def _failed_reason(name: str, task: Task, failure: str) -> str:
    """The one line ``ls`` shows for a spawn that failed after it created the branch."""
    return (
        f"spawn failed ({failure}) after creating {branch_of(task.slug)};"
        f" delete the branch or run plan.sh done {name} {task.slug}"
    )


def cmd_next(args: argparse.Namespace) -> int:
    _project, name, path = resolve_plan(args.plan)
    if not path.is_file():
        raise UsageError(f"no plan '{name}'; create it with plan.sh add {name} --slug S --brief FILE")
    rc = 0
    with locked(path):
        plan = load(path)
        refresh(plan, events.state_dir())
        if not args.dry_run:
            save(path, plan)
        started = {task.slug for task in ready(plan)}
        dependents = {dep for task in plan.tasks for dep in task.blocked_by}
        by_slug = {task.slug: task for task in plan.tasks}
        limit = spawn_timeout()
        for task in plan.tasks:
            if task.slug in started:
                if args.dry_run:
                    print(f"would start {task.slug}")
                    continue
                try:
                    done = subprocess.run(
                        _spawn_cmd(plan, task, task.slug in dependents),
                        timeout=limit,
                        capture_output=True,
                        text=True,
                    )
                except subprocess.TimeoutExpired as expired:
                    done = None
                    partial = expired.stdout or ""
                    if isinstance(partial, bytes):
                        partial = partial.decode("utf-8", "replace")
                    if partial:
                        print(partial, end="" if partial.endswith("\n") else "\n")
                failure = _spawn_failure(done, limit)
                undelivered = undelivered_brief(done)
                _echo_spawn(done, skip=undelivered)
                if undelivered is not None:
                    # Spawned, not started: the worker exists but never got its brief.
                    task.status = Status.RUNNING
                    task.reason = None
                    save(path, plan)
                    print(f"started {task.slug} ({_started_label(task)}) without its brief")
                    print("the worktree and terminal exist, so the task stays running; deliver the brief with:")
                    print(undelivered)
                    rc = 1
                    continue
                if failure is None:
                    task.status = Status.RUNNING
                    save(path, plan)
                    print(f"started {task.slug} ({_started_label(task)})")
                    continue
                rc = 1
                # The pinned one-line failure, unchanged for a spawn that changed nothing.
                suffix = "; see output above" if done is not None else ""
                print(f"spawn failed: {task.slug} ({failure}){suffix}")
                if branch_head(plan.repo, task.slug) is None:
                    continue  # nothing left behind: the task stays pending and can be retried
                task.status = Status.FAILED
                task.reason = _failed_reason(name, task, failure)
                save(path, plan)
                print(f"marked {task.slug} failed: {task.reason}")
            elif task.status is Status.PENDING:
                failed = [dep for dep in task.blocked_by if dep in by_slug and by_slug[dep].status is Status.FAILED]
                if failed:
                    print(
                        f"blocked: {task.slug} waits on {failed[0]}, which failed;"
                        f" fix it or run plan.sh done {name} {failed[0]}"
                    )
                else:
                    print(f"waiting {task.slug} (after {', '.join(task.blocked_by)})")
        counts = summary(plan)
        if counts["total"] and counts["verified"] == counts["total"]:
            print(f"plan complete: {name}")
        elif not started and counts["running"]:
            running = [task.slug for task in plan.tasks if task.status is Status.RUNNING]
            print(f"nothing ready; running: {', '.join(running)}")
    return rc


def cmd_done(args: argparse.Namespace) -> int:
    _project, name, path = resolve_plan(args.plan)
    if not path.is_file():
        raise UsageError(f"no plan '{name}'; create it with plan.sh add {name} --slug S --brief FILE")
    with locked(path):
        plan = load(path)
        task = next((item for item in plan.tasks if item.slug == args.slug), None)
        if task is None:
            raise UsageError(f"no task '{args.slug}' in plan {name}; plan.sh ls {name}")
        task.status = Status.VERIFIED
        task.reason = None  # the hand verification replaces the recorded spawn failure
        validate(plan)
        save(path, plan)
    print(summary_line(name, plan))
    return 0


# --- CLI ----------------------------------------------------------------------


class _Parser(argparse.ArgumentParser):
    """Usage errors are one line and exit 2."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise UsageError(f"plan: {message}; plan.sh --help")


def build_parser() -> _Parser:
    parser = _Parser(prog="plan.sh", add_help=True, description=HELP)
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add", help="append one task to a plan (dependencies first)")
    add.add_argument("plan")
    add.add_argument("--slug", required=True)
    add.add_argument("--brief", required=True)
    add.add_argument("--role", default="impl")
    add.add_argument("--group", default=None)
    add.add_argument("--blocked-by", dest="blocked_by", default=None)
    add.add_argument("--repo", default=None)
    add.add_argument("--base", default=None)
    add.add_argument("--merge-required", dest="merge_required", action="store_true")

    ls = sub.add_parser("ls", help="plans of this project, or one plan's tasks")
    ls.add_argument("plan", nargs="?", default=None)
    ls.add_argument("--json", action="store_true")

    nxt = sub.add_parser("next", help="start every task whose dependencies are done")
    nxt.add_argument("plan")
    nxt.add_argument("--dry-run", dest="dry_run", action="store_true")

    done = sub.add_parser("done", help="mark a task verified by hand")
    done.add_argument("plan")
    done.add_argument("slug")
    return parser


COMMANDS = {"add": cmd_add, "ls": cmd_ls, "next": cmd_next, "done": cmd_done}


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
        return COMMANDS[args.command](args)
    except UsageError as err:
        print(str(err), file=sys.stderr)
        return 2
    except PlanError as err:
        print(str(err), file=sys.stderr)
        return 2
    except OSError as err:  # includes StateGuardError; every such message is one line
        print(str(err), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
