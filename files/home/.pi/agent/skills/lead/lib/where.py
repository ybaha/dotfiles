#!/usr/bin/env python3
"""Lead catch-up view: workers + ledger. Keep in_scope / lead match in sync with lib.sh LEAD_MATCH_JQ."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from activity import helpers_active  # noqa: E402  (lib/activity.py: shared with watch.py)
import plan  # noqa: E402  (lib/plan.py: the plans of this project)
import verify  # noqa: E402  (lib/verify.py: did a finished worker's work pass?)

try:
    from typing import Any
except ImportError:
    pass  # py3.8

GIT_ENV = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
LEDGER_SH = SCRIPTS_DIR / "ledger.sh"
SLUG_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
REG_FILE_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*\.json$")
FS = "\x1f"
USAGE = "Usage: where.sh [--project P] [--max-lines N]"
VERIFIED_HEADER = "VERIFIED, WAITING FOR MERGE"
UNVERIFIED_HEADER = "DONE, UNVERIFIED"
UNMERGED_HEADER = "Verified, unmerged"
DEFAULT_UNMERGED_HOURS = 6.0
DONE_AT_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
MINUTE = 60
HOUR = 60 * MINUTE
DAY = 24 * HOUR
VERIFY_PART = {
    "running": "verifying",
    "none": "not verified",
    "stale": "stale verify",
    "unverified": "no brief header",
}
SECTION_ENTRY_MAX = 6
GIT_TIMEOUT = 10
# Pi sessions are large: read a worker's newest few files, each streamed with a cheap prefilter.
# A session line with a tool call always spells the call name exactly this way (compact JSON).
SESSION_FILE_MAX = 8
AGENT_CALL_MARK = '"name":"Agent"'
WORKER_HINT = "where.sh --max-lines 40"
LEDGER_HINT = "ledger.sh render"


def die(msg: str) -> None:
    print(msg, file=sys.stderr)
    sys.exit(2)


def trim(s: str, n: int) -> str:
    if len(s) <= n:
        return s
    return s[: n - 1] + "…"


def trim90(s: str) -> str:
    return trim(s, 90)


def trim50(s: str) -> str:
    return trim(s, 50)


def trim100(s: str) -> str:
    return trim(s, 100)


def join_by(sep: str, parts: list[str]) -> str:
    return sep.join(parts)


def slug_list_line(prefix: str, slugs: list[str]) -> str:
    if not slugs:
        return ""
    if len(slugs) <= 5:
        return f"{prefix} {join_by(', ', slugs)}"
    return f"{prefix} {join_by(', ', slugs[:5])}, +{len(slugs) - 5}"


def done_age_seconds(path: Path, now: float) -> float | None:
    """Seconds since the done marker's ``at``; None when the marker or its stamp is unreadable."""
    if not path.is_file() or path.is_symlink():
        return None
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    at = raw.get("at") if isinstance(raw, dict) else None
    if not isinstance(at, str):
        return None
    try:
        stamped = datetime.strptime(at, DONE_AT_FORMAT).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None
    return max(0.0, now - stamped)


def stamp_seconds(raw: object) -> float | None:
    """Seconds since the epoch for a state timestamp (``2026-01-02T03:04:05Z``); None if unreadable."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return datetime.strptime(raw, DONE_AT_FORMAT).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def format_age(seconds: float | None) -> str:
    """``40m`` under an hour, ``2h`` under two days, else ``2d``; unknown omits the age."""
    if seconds is None:
        return ""
    if seconds < HOUR:
        return f"{int(seconds // MINUTE)}m"
    if seconds < 2 * DAY:
        return f"{int(seconds // HOUR)}h"
    return f"{int(seconds // DAY)}d"


def unmerged_hours() -> float:
    """``LEAD_UNMERGED_HOURS`` (hours) or 6; a bad or non-positive value falls back to 6."""
    raw = os.environ.get("LEAD_UNMERGED_HOURS", "")
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_UNMERGED_HOURS
    return value if value > 0 else DEFAULT_UNMERGED_HOURS


def format_hours(hours: float) -> str:
    return f"{hours:g}"


def unmerged_flag_line(entries: list[str], hours: float) -> str:
    """The top-of-view reminder for verified workers older than the threshold; empty when none."""
    if not entries:
        return ""
    return f"{UNMERGED_HEADER} > {format_hours(hours)} h: {join_by(', ', entries)}"


def age_order(seconds: float | None) -> tuple[int, float]:
    """Sort key: oldest first, a worker without a readable stamp last."""
    return (1, 0.0) if seconds is None else (0, -seconds)


def entry_line(slug: str, parts: list[str], age: str) -> str:
    if age:
        parts = [*parts, age]
    return f"{slug} ({join_by(', ', parts)})"


def sessions_root() -> Path:
    """Where Pi stores its session files (``PI_SESSIONS_DIR`` overrides it, for tests)."""
    raw = os.environ.get("PI_SESSIONS_DIR")
    return Path(raw) if raw else Path.home() / ".pi/agent/sessions"


def sessions_dir(worktree: str, root: Path | None = None) -> Path | None:
    """Pi's session folder for a worker cwd, or None when there is none.

    Pi names the folder after the cwd: ``/home/x/wt`` becomes ``--home-x-wt--`` under the sessions
    root. A worker that never ran (or a machine where Pi was not used) simply has no folder.
    """
    if not worktree:
        return None
    directory = (root or sessions_root()) / ("--" + worktree.strip("/").replace("/", "-") + "--")
    return directory if directory.is_dir() else None


def line_agent_calls(line: str) -> int:
    """Agent tool calls in one session line (an assistant message may carry several)."""
    if AGENT_CALL_MARK not in line:
        return 0
    try:
        entry = json.loads(line)
    except ValueError:
        return 0  # a torn last line of a session being written right now
    message = entry.get("message") if isinstance(entry, dict) else None
    if not isinstance(message, dict):
        return 0
    content = message.get("content")
    if not isinstance(content, list):
        return 0
    return sum(
        1
        for item in content
        if isinstance(item, dict) and item.get("type") == "toolCall" and item.get("name") == "Agent"
    )


def file_agent_calls(path: Path) -> int:
    """Agent tool calls in one session file: streamed whole, lines without the mark are skipped.

    Not the head or a byte window: a 5 MB session can end with the helpers that matter, and the
    substring prefilter keeps a whole-file pass cheap.
    """
    total = 0
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if AGENT_CALL_MARK not in line:
                    continue
                total += line_agent_calls(line)
    except OSError:
        return 0
    return total


def agent_calls(worktree: str, since: float | None = None) -> int | None:
    """Agent tool calls in a worker's Pi sessions, or None when the session folder is missing.

    Only files written after ``since`` (the worker's ``spawnedAt``) are read: an older session in the
    same cwd belongs to a previous worker and its helpers are not this worker's delegation.
    """
    directory = sessions_dir(worktree)
    if directory is None:
        return None
    try:
        paths = sorted(directory.glob("*.jsonl"))
    except OSError:
        return None
    selected = []
    for path in paths:
        try:
            if since is None or path.stat().st_mtime >= since:
                selected.append(path)
        except OSError:
            continue
    return sum(file_agent_calls(path) for path in selected[-SESSION_FILE_MAX:])


def helpers_suffix(worktree: str, spawned_at: float | None) -> str:
    """``· N helpers`` for a worker line: how many subagents its own session launched."""
    count = agent_calls(worktree, spawned_at)
    return "" if count is None else f" · {count} helpers"


def section_line(header: str, entries: list[str]) -> str:
    """One section on one line: at most six entries, then ``, +N more``."""
    if len(entries) <= SECTION_ENTRY_MAX:
        return f"{header}: {join_by(', ', entries)}"
    shown = join_by(", ", entries[:SECTION_ENTRY_MAX])
    return f"{header}: {shown}, +{len(entries) - SECTION_ENTRY_MAX} more"


def finished_entry(
    root: Path, slug: str, head: str, ahead: int, dirty: int, age: str
) -> tuple[bool, str]:
    """(verified?, entry) for a worker with a done marker and a branch that is not merged.

    An unknown branch head cannot be verified: ``verify.status`` would compare against nothing,
    so the worker is reported unverified and says why instead.
    """
    if not head:
        return False, entry_line(slug, ["head unknown"], age)
    vstatus = verify.status(root, slug, head)
    if vstatus == "verified":
        parts = [f"{ahead} ahead"] + (["dirty"] if dirty else [])
        return True, entry_line(slug, parts, age)
    return False, entry_line(slug, [verify_part(root, slug, vstatus)], age)


def verify_part(root: Path, slug: str, vstatus: str) -> str:
    """The one word that says why a finished worker does not count as verified."""
    if vstatus == "unverified":
        return VERIFY_PART["unverified"]
    if vstatus == "failed":
        result = verify.load_result(root, slug)
        if result is not None and result.limited:
            # A result the verifier could not complete: no brief header to check the work against,
            # so the missing header is the reason, not the checks it could not run.
            return VERIFY_PART["unverified"]
        if result is not None and result.reasons:
            return f"verify failed: {trim50(result.reasons[0])}"
        return "verify failed"
    return VERIFY_PART.get(vstatus, "not verified")


def format_plan_line(name: str, counts: dict[str, int]) -> str:
    parts = [f"{counts['verified']}/{counts['total']} verified"]
    for key in ("running", "ready", "blocked", "failed"):
        if counts[key]:
            parts.append(f"{counts[key]} {key}")
    line = f"PLAN {name}: {join_by(', ', parts)}"
    if counts["ready"]:
        line += f" (plan.sh next {name})"
    return line


def plan_is_complete(counts: dict[str, int]) -> bool:
    """A plan with nothing left to do stays silent, so the view can still say nothing open."""
    return counts["verified"] == counts["total"]


def unreadable_plan_line(filename: str, err: object) -> str:
    """One line for a plan file that will not load; the reason is one clipped line."""
    reason = str(err).strip().splitlines()
    return f"PLAN {filename}: unreadable ({trim(reason[0] if reason else 'unknown', 60)}); check with plan.sh ls"


def load_plans(project: str) -> tuple[list["plan.Plan"], list[str]]:
    """This project's plans and one ``unreadable`` line per broken plan file."""
    try:
        directory = plan.plans_dir() / plan.project_dir(project)
    except plan.UsageError:
        return [], []
    try:
        paths = sorted(directory.glob("*.json"))
    except OSError:
        return [], []
    loaded: list["plan.Plan"] = []
    unreadable: list[str] = []
    for path in paths:
        try:
            loaded.append(plan.load(path))
        except (plan.PlanError, OSError) as err:
            unreadable.append(unreadable_plan_line(path.name, err))
    return loaded, unreadable


def plan_lines(
    plans: list["plan.Plan"], unreadable: list[str], root: Path, heads: dict, cache: "RepoBranchCache"
) -> list[str]:
    """One line per plan of this project from the batched git lookups; nothing is ever saved."""
    lines = list(unreadable)
    for target in plans:
        repo, base = str(Path(target.repo)), target.base

        def head_of(slug: str, repo: str = repo) -> str | None:
            return heads.get((repo, slug)) or None

        def merged_of(slug: str, repo: str = repo, base: str = base) -> bool:
            return cache.branch_merged(repo, base, slug)

        refreshed = plan.refresh(target, root, head_of=head_of, merged_of=merged_of)
        counts = plan.summary(refreshed)
        if plan_is_complete(counts):
            continue
        lines.append(format_plan_line(target.name, counts))
    return lines


def parked_fix_part(fix: object) -> str | None:
    """``4 rounds; revert or re-scope`` for a parked fix loop, None for every other worker."""
    if not isinstance(fix, dict) or fix.get("parked") is not True:
        return None
    rounds = fix.get("round")
    if isinstance(rounds, int) and not isinstance(rounds, bool) and rounds > 0:
        return f"{rounds} rounds; revert or re-scope"
    return "revert or re-scope"


def left_its_spawn(base_sha: str, head: str, has_done: bool) -> bool:
    """A branch tip equal to the state's ``baseSha`` is a fresh spawn, not a merge.

    ``spawn.sh`` creates ``worktree/<slug>`` at the base sha, so an untouched worker is an
    ancestor of the base branch and would otherwise look merged. Without both shas the
    comparison proves nothing, and a done marker is what makes a branch finished.
    """
    if has_done:
        return True
    return bool(base_sha and head and base_sha != head)


def state_dir() -> Path:
    raw = os.environ.get("WORKTREE_WATCHERS_DIR")
    return Path(raw) if raw else Path.home() / ".pi/agent/state/worktree-watchers"


def git_repo_basename(cwd: Path | None = None) -> str:
    cwd = cwd or Path.cwd()
    try:
        common = subprocess.check_output(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=cwd,
            stderr=subprocess.DEVNULL,
            text=True,
            env=GIT_ENV,
        ).strip()
        if common.endswith("/.git") or Path(common).is_dir():
            main_root = Path(common).parent
        else:
            main_root = Path(
                subprocess.check_output(
                    ["git", "rev-parse", "--show-toplevel"],
                    cwd=cwd,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    env=GIT_ENV,
                ).strip()
            )
        return main_root.name
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        return cwd.name


def valid_slug(slug: str) -> bool:
    return bool(slug and SLUG_RE.match(slug) and len(slug) <= 16)


def resolve_fields(data: dict) -> tuple[str, str, str]:
    """Return (worktreePath, repoRoot, base)."""
    wt = data.get("worktreePath") or ""
    if not wt:
        log_file = data.get("logFile") or ""
        if log_file:
            wt = str(Path(log_file).parent)
    repo = data.get("repoRoot") or ""
    if not repo and wt:
        try:
            common = subprocess.check_output(
                ["git", "-C", wt, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                stderr=subprocess.DEVNULL,
                text=True,
                env=GIT_ENV,
            ).strip()
            if common:
                repo = str(Path(common).parent)
        except (subprocess.CalledProcessError, FileNotFoundError, OSError):
            pass
    base = data.get("base") or ""
    if not base and repo:
        try:
            base = subprocess.check_output(
                ["git", "-C", repo, "symbolic-ref", "--short", "HEAD"],
                stderr=subprocess.DEVNULL,
                text=True,
                env=GIT_ENV,
            ).strip()
        except (subprocess.CalledProcessError, FileNotFoundError, OSError):
            pass
    base = base or "master"
    return wt, repo, base


def in_scope(data: dict, project_filter: str, lead_terminal: str, lead_cwd: str) -> bool:
    # Mirrors lib.sh matches_lead / REG_SCOPE_JQ in where.sh
    if project_filter:
        _wt, repo, _base = resolve_fields(data)
        basename = Path(repo).name if repo else ""
        return basename == project_filter
    if lead_terminal:
        lead = data.get("lead") or {}
        return lead.get("terminal") == lead_terminal or lead.get("cwd") == lead_cwd
    lead = data.get("lead") or {}
    return lead.get("cwd") == lead_cwd


def inbox_file(slug: str, root: Path) -> Path:
    return root / "inbox" / f"{slug}.jsonl"


def done_marker_file(slug: str, root: Path) -> Path:
    return root / "done" / f"{slug}.json"


def newest_inbox_ts(path: Path) -> int:
    if not path.is_file() or path.is_symlink():
        return 0
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            if size > 65536:
                f.seek(size - 65536)
            chunk = f.read()
    except OSError:
        return 0
    newest = 0
    for line in chunk.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            ts = obj.get("ts")
            if isinstance(ts, int) and ts > newest:
                newest = ts
        except json.JSONDecodeError:
            continue
    return newest


def fetch_hc() -> dict:
    try:
        out = subprocess.run(
            ["timeout", "5", "hc", "ls"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if out.returncode == 0 and out.stdout.strip():
            return json.loads(out.stdout)
    except (subprocess.TimeoutExpired, json.JSONDecodeError, FileNotFoundError, OSError):
        pass
    return {"terminals": []}


def ledger_storage_dir() -> Path:
    raw = os.environ.get("LEDGER_DIR")
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".pi/agent/state/ledger"


def sanitize_ledger_project(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
    return s if s and s not in (".", "..") else "_"


def ledger_json_path(project_filter: str, cwd: Path | None = None) -> Path:
    proj = project_filter if project_filter else git_repo_basename(cwd)
    return ledger_storage_dir() / f"{sanitize_ledger_project(proj)}.json"


def fetch_ledger(project_filter: str, *, open_only: bool = True) -> tuple[list, bool]:
    """Return (items, unreadable)."""
    args = [str(LEDGER_SH)]
    if project_filter:
        args.extend(["--project", project_filter])
    args.extend(["ls", "--json"])
    if open_only:
        args.append("--open")
    try:
        out = subprocess.run(args, capture_output=True, text=True, timeout=60)
        if out.returncode != 0:
            err = (out.stderr or "").strip().splitlines()
            if err and "ledger unreadable:" in err[0]:
                return [], True
            return [], False
        if not out.stdout.strip():
            return [], False
        return json.loads(out.stdout), False
    except (subprocess.TimeoutExpired, json.JSONDecodeError, FileNotFoundError, OSError):
        return [], False


SECTION_CAPS_DEFAULT = {"needs": 6, "ready": 2, "running": 3, "parked": 2, "decided": 1}
DROP_SECTION_ORDER = ("decided", "parked", "running", "ready", "needs")


def allocate_section_caps(max_lines: int, has_stale: int | bool) -> dict[str, int]:
    caps = dict(SECTION_CAPS_DEFAULT)
    budget = max_lines - int(has_stale)
    while sum(caps.values()) > budget:
        for key in DROP_SECTION_ORDER:
            if caps[key] > 0:
                caps[key] -= 1
                break
        else:
            break
    return caps


def cap_section(header: str, entries: list[str], cap: int, hint: str) -> tuple[list[str], int]:
    if not entries or cap <= 0:
        return [], len(entries)
    if len(entries) <= cap:
        lines = [f"{header}: {entries[0]}"]
        lines.extend(f"  {e}" for e in entries[1:])
        return lines, 0
    show = entries[: cap - 1]
    hidden = len(entries) - len(show)
    if not show:
        return [f"{header}: +{hidden} more ({hint})"], hidden
    lines = [f"{header}: {show[0]}"]
    lines.extend(f"  {e}" for e in show[1:])
    lines.append(f"  +{hidden} more ({hint})")
    return lines, hidden


def render_ready_pair(verified: list[str], unverified: list[str], cap: int) -> tuple[list[str], int]:
    """VERIFIED and DONE, UNVERIFIED: one line each, together within the old READY cap.

    Verified goes first so it keeps the last line; a section that does not fit is counted into
    the one overflow note at the end of the view instead of getting a note of its own.
    """
    lines: list[str] = []
    hidden = 0
    budget = cap
    for header, entries in ((VERIFIED_HEADER, verified), (UNVERIFIED_HEADER, unverified)):
        if not entries:
            continue
        if budget > 0:
            lines.append(section_line(header, entries))
            budget -= 1
        else:
            hidden += len(entries)
    return lines, hidden


def format_decided_line(items: list[tuple[int, str]]) -> str:
    n = len(items)
    item_id, text = max(items, key=lambda x: x[0])
    base = f"DECIDED FOR YOU: {n} (latest #{item_id} {text}; undo with ledger.sh undo ID)"
    return trim(base, 120)


def build_hc_maps(hc_json: dict) -> tuple[dict, dict]:
    by_addr: dict[str, tuple[str, str]] = {}
    by_name: dict[str, tuple[str, str, str]] = {}
    for t in hc_json.get("terminals") or []:
        if t.get("state") != "live":
            continue
        addr = t.get("address") or ""
        if not addr:
            continue
        name = t.get("name") or ""
        status = t.get("status") or "unknown"
        state = t.get("state") or "live"
        by_addr[addr] = (status, state)
        by_name[name] = (status, state, addr)
    return by_addr, by_name


def hc_worker_status(
    slug: str, term_addr: str, by_addr: dict, by_name: dict
) -> tuple[str, str, bool]:
    if term_addr and term_addr in by_addr:
        status, state = by_addr[term_addr]
        return status, state, True
    if slug in by_name:
        status, state, _addr = by_name[slug]
        return status, state, True
    return "", "", False


class RepoBranchCache:
    def __init__(self) -> None:
        self._loaded: set[str] = set()
        self.has_branch: set[str] = set()
        self.merged_branch: set[str] = set()

    def key(self, repo: str, base: str) -> str:
        return f"{repo}{FS}{base}"

    def branch_key(self, repo: str, base: str, br: str) -> str:
        return f"{self.key(repo, base)}{FS}{br}"

    def load(self, repo: str, base: str) -> None:
        k = self.key(repo, base)
        if k in self._loaded:
            return
        self._loaded.add(k)
        if not repo or not Path(repo).is_dir():
            return
        try:
            out = subprocess.check_output(
                ["git", "-C", repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/worktree/"],
                stderr=subprocess.DEVNULL,
                text=True,
                env=GIT_ENV,
            )
            for br in out.splitlines():
                br = br.strip()
                if br:
                    self.has_branch.add(self.branch_key(repo, base, br))
        except (subprocess.CalledProcessError, FileNotFoundError, OSError):
            pass
        try:
            out = subprocess.check_output(
                [
                    "git",
                    "-C",
                    repo,
                    "for-each-ref",
                    f"--merged={base}",
                    "--format=%(refname:short)",
                    "refs/heads/worktree/",
                ],
                stderr=subprocess.DEVNULL,
                text=True,
                env=GIT_ENV,
            )
            for br in out.splitlines():
                br = br.strip()
                if br:
                    self.merged_branch.add(self.branch_key(repo, base, br))
        except (subprocess.CalledProcessError, FileNotFoundError, OSError):
            pass

    def has_worktree_branch(self, repo: str, base: str, slug: str) -> bool:
        self.load(repo, base)
        return self.branch_key(repo, base, f"worktree/{slug}") in self.has_branch

    def branch_merged(self, repo: str, base: str, slug: str) -> bool:
        self.load(repo, base)
        return self.branch_key(repo, base, f"worktree/{slug}") in self.merged_branch


def git_ahead_count(wt: str, repo: str, base: str, slug: str, cache: RepoBranchCache) -> int:
    br = f"worktree/{slug}"
    try:
        if repo and Path(repo).is_dir() and cache.has_worktree_branch(repo, base, slug):
            out = subprocess.check_output(
                ["git", "-C", repo, "rev-list", "--count", f"{base}..{br}"],
                stderr=subprocess.DEVNULL,
                text=True,
                env=GIT_ENV,
            ).strip()
            return int(out) if out.isdigit() else 0
        if wt and Path(wt).is_dir():
            subprocess.check_output(
                ["git", "-C", wt, "rev-parse", "--verify", base],
                stderr=subprocess.DEVNULL,
                env=GIT_ENV,
            )
            out = subprocess.check_output(
                ["git", "-C", wt, "rev-list", "--count", f"{base}..HEAD"],
                stderr=subprocess.DEVNULL,
                text=True,
                env=GIT_ENV,
            ).strip()
            return int(out) if out.isdigit() else 0
    except (subprocess.CalledProcessError, FileNotFoundError, OSError, ValueError):
        pass
    return 0


def branch_head_sha(repo: str, wt: str, base: str, slug: str, cache: RepoBranchCache) -> str:
    """Tip of ``worktree/<slug>`` in the repo, else the worktree's HEAD; "" when unknown."""
    br = f"worktree/{slug}"
    try:
        if repo and Path(repo).is_dir() and cache.has_worktree_branch(repo, base, slug):
            return subprocess.check_output(
                ["git", "-C", repo, "rev-parse", "--verify", br],
                stderr=subprocess.DEVNULL,
                text=True,
                env=GIT_ENV,
            ).strip()
        if wt and Path(wt).is_dir():
            return subprocess.check_output(
                ["git", "-C", wt, "rev-parse", "--verify", "HEAD"],
                stderr=subprocess.DEVNULL,
                text=True,
                env=GIT_ENV,
            ).strip()
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        pass
    return ""


def plan_branch_head(repo: str, slug: str) -> str:
    """Tip of ``worktree/<slug>`` for a plan task; "" when the branch is gone."""
    if not repo or not Path(repo).is_dir():
        return ""
    try:
        out = subprocess.run(
            ["git", "-C", repo, "rev-parse", "--verify", "--quiet", f"refs/heads/worktree/{slug}"],
            capture_output=True,
            text=True,
            env=GIT_ENV,
            timeout=GIT_TIMEOUT,
        )
    except (subprocess.CalledProcessError, FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def worktree_dirty(wt: str) -> bool:
    if not wt or not Path(wt).is_dir():
        return False
    try:
        out = subprocess.check_output(
            ["git", "-C", wt, "status", "--porcelain"],
            stderr=subprocess.DEVNULL,
            text=True,
            env=GIT_ENV,
        )
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        return False
    for line in out.splitlines():
        if len(line) < 4:
            continue
        path = line[3:].strip()
        if path.startswith(".herdr-"):
            continue
        return True
    return False


def format_need_line(item_id: int, text: str, rec: str = "") -> str:
    text = trim90(text)
    if rec:
        return f"#{item_id} {text} (rec: {trim50(rec)})"
    return f"#{item_id} {text}"


def run_cmd_lines(cmd: list[str], timeout_s: int) -> list[str]:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s + 2)
        if out.returncode == 0:
            return out.stdout.splitlines()
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        pass
    return []


def main() -> None:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--project", dest="project_filter", default="")
    parser.add_argument("--max-lines", dest="max_lines", type=int, default=15)
    parser.add_argument("-h", "--help", action="store_true")
    args, rest = parser.parse_known_args()
    if args.help or rest:
        die(USAGE)
    if args.max_lines <= 0:
        die(USAGE)

    project_filter = args.project_filter or ""
    max_lines = args.max_lines
    lead_terminal = os.environ.get("HC_TERMINAL_ID", "") or ""
    lead_cwd = os.getcwd()
    proj = project_filter if project_filter else git_repo_basename()

    hc_json = fetch_hc()
    ledger_json, ledger_unreadable = fetch_ledger(project_filter, open_only=True)
    ledger_all, _ = fetch_ledger(project_filter, open_only=False)
    by_addr, by_name = build_hc_maps(hc_json)

    ledger_newest = 0
    for row in ledger_all:
        for k in ("updated_at", "asked_at"):
            v = row.get(k)
            if isinstance(v, int) and v > ledger_newest:
                ledger_newest = v

    needs_ledger: list[tuple[int, int, str]] = []
    verified_parts: list[tuple[tuple[int, float], str]] = []
    unverified_parts: list[tuple[tuple[int, float], str]] = []
    unmerged_parts: list[tuple[tuple[int, float], str]] = []
    merged_clean_slugs: list[str] = []
    parked_fix_parts: list[str] = []
    running_worker_slugs: list[str] = []
    running_idle_slugs: list[str] = []
    running_ledger: list[tuple[int, str]] = []
    parked_ledger: list[tuple[int, str]] = []
    decided_items: list[tuple[int, str]] = []
    inbox_newest = 0
    error_slugs: list[str] = []
    blocked_slugs: list[str] = []
    exited_slugs: list[str] = []

    for row in ledger_json:
        kind = row.get("kind") or ""
        item_id = row.get("id")
        text = row.get("text") or ""
        rec = row.get("rec") or ""
        revive = row.get("revive") or ""
        item_status = row.get("status") or ""
        asked = row.get("asked_at") if isinstance(row.get("asked_at"), int) else 0
        if kind == "need":
            needs_ledger.append((asked, item_id, format_need_line(item_id, text, rec)))
        elif kind == "only-you":
            needs_ledger.append((asked, item_id, format_need_line(item_id, text)))
        elif kind == "running":
            running_ledger.append((item_id, f"#{item_id} {trim90(text)}"))
        elif kind == "parked":
            if revive:
                parked_ledger.append((item_id, f"#{item_id} {trim90(text)} (revive: {trim50(revive)})"))
            else:
                parked_ledger.append((item_id, f"#{item_id} {trim90(text)}"))
        elif kind == "decided" and item_status == "open":
            decided_items.append((item_id, trim90(text)))

    root = state_dir()
    cache = RepoBranchCache()
    plans, unreadable_plans = load_plans(proj)
    worker_rows: list[dict] = []
    git_jobs: list[dict] = []

    if root.is_dir():
        for path in sorted(root.glob("*.json")):
            if path.name.startswith(".") or not REG_FILE_RE.match(path.name):
                continue
            try:
                data = json.loads(path.read_text())
            except (json.JSONDecodeError, OSError):
                continue
            slug = data.get("slug") or ""
            if not valid_slug(slug):
                continue
            if not in_scope(data, project_filter, lead_terminal, lead_cwd):
                continue

            wt, repo, base = resolve_fields(data)
            term_addr = data.get("terminal") or ""
            hc_status, hc_state, live = hc_worker_status(slug, term_addr, by_addr, by_name)

            has_branch = cache.has_worktree_branch(repo, base, slug) if repo else False
            merged = cache.branch_merged(repo, base, slug) if repo else False

            if not live and not has_branch:
                continue
            if not live and merged:
                continue

            ibox = inbox_file(slug, root)
            ts = newest_inbox_ts(ibox)
            if ts > inbox_newest:
                inbox_newest = ts

            done_path = done_marker_file(slug, root)
            has_done = done_path.is_file() and not done_path.is_symlink()

            need_ahead = need_dirty = need_head = False
            if has_branch and not merged:
                if has_done:
                    need_ahead = need_dirty = need_head = True
                if not live or hc_state == "finished":
                    if not has_done:
                        need_ahead = True
                if hc_status in ("idle", "done") and not has_done:
                    need_ahead = True
            if merged and live and has_branch:
                need_dirty = need_head = True

            row = {
                "slug": slug,
                "hc_status": hc_status,
                "hc_state": hc_state,
                "live": live,
                "has_branch": has_branch,
                "merged": merged,
                "has_done": has_done,
                "wt": wt,
                "repo": repo,
                "base": base,
                "base_sha": data.get("baseSha") if isinstance(data.get("baseSha"), str) else "",
                "spawned_at": stamp_seconds(data.get("spawnedAt")),
                "fix": data.get("fix"),
                "ahead": 0,
                "dirty": 0,
                "head": "",
            }
            worker_rows.append(row)
            if need_ahead or need_dirty or need_head:
                git_jobs.append(
                    {
                        "row": row,
                        "need_ahead": need_ahead,
                        "need_dirty": need_dirty,
                        "need_head": need_head,
                    }
                )

    ahead_dirty: dict[str, tuple[int, int, str]] = {}
    plan_heads: dict[tuple[str, str], str] = {}

    def _git_task(job: dict) -> tuple[str, int, int, str]:
        row = job["row"]
        slug = row["slug"]
        a = git_ahead_count(row["wt"], row["repo"], row["base"], slug, cache) if job["need_ahead"] else 0
        d = 1 if job["need_dirty"] and worktree_dirty(row["wt"]) else 0
        h = ""
        if job["need_head"]:
            h = branch_head_sha(row["repo"], row["wt"], row["base"], slug, cache)
        return slug, a, d, h

    def _plan_head_task(repo: str, slug: str) -> tuple[tuple[str, str], str]:
        return (repo, slug), plan_branch_head(repo, slug)

    # Plan tasks need the same two lookups per task that workers batch here: the branch tip and
    # ``worktree/*`` merged into the base. Both run in this pool, so plan lines cost no git call
    # on the main thread and no per-task ``merge-base --is-ancestor`` at all.
    plan_head_jobs: list[tuple[str, str]] = []
    plan_cache_jobs: list[tuple[str, str]] = []
    for target in plans:
        repo, base = str(Path(target.repo)), target.base
        if (repo, base) not in plan_cache_jobs:
            plan_cache_jobs.append((repo, base))
        for task in target.tasks:
            if (repo, task.slug) not in plan_head_jobs:
                plan_head_jobs.append((repo, task.slug))

    if git_jobs or plan_head_jobs or plan_cache_jobs:
        with ThreadPoolExecutor(max_workers=8) as ex:
            worker_futs = [ex.submit(_git_task, j) for j in git_jobs]
            head_futs = [ex.submit(_plan_head_task, repo, slug) for repo, slug in plan_head_jobs]
            cache_futs = [ex.submit(cache.load, repo, base) for repo, base in plan_cache_jobs]
            for fut in as_completed(worker_futs):
                slug, a, d, h = fut.result()
                ahead_dirty[slug] = (a, d, h)
            for fut in as_completed(head_futs):
                key, sha = fut.result()
                plan_heads[key] = sha
            for fut in as_completed(cache_futs):
                fut.result()

    now = time.time()
    unmerged_threshold_hours = unmerged_hours()
    unmerged_threshold_sec = unmerged_threshold_hours * HOUR

    for row in worker_rows:
        slug = row["slug"]
        if slug in ahead_dirty:
            row["ahead"], row["dirty"], row["head"] = ahead_dirty[slug]
        hc_status = row["hc_status"]
        hc_state = row["hc_state"]
        live = row["live"]
        has_branch = row["has_branch"]
        merged = row["merged"]
        has_done = row["has_done"]
        ahead = row["ahead"]
        dirty = row["dirty"]
        head = row["head"]

        fix_part = parked_fix_part(row["fix"])
        if fix_part is not None:
            parked_fix_parts.append(f"{slug} ({fix_part})")

        if hc_status == "error":
            error_slugs.append(slug)
        if hc_status == "blocked":
            blocked_slugs.append(slug)

        terminal_dead = (not live) or hc_state == "finished"
        if terminal_dead and not has_done and not merged and has_branch and ahead > 0:
            exited_slugs.append(slug)

        if has_done and not merged and has_branch and ahead > 0:
            age_seconds = done_age_seconds(done_marker_file(slug, root), now)
            age = format_age(age_seconds)
            is_verified, entry = finished_entry(root, slug, head, ahead, dirty, age)
            entry += helpers_suffix(row["wt"], row["spawned_at"])
            if is_verified:
                verified_parts.append((age_order(age_seconds), entry))
                if age_seconds is not None and age_seconds > unmerged_threshold_sec:
                    unmerged_parts.append((age_order(age_seconds), f"{slug} {age}"))
            else:
                unverified_parts.append((age_order(age_seconds), entry))
        if live and merged and has_branch and not dirty and left_its_spawn(row["base_sha"], head, has_done):
            merged_clean_slugs.append(slug)

        if hc_status == "working":
            running_worker_slugs.append(slug + helpers_suffix(row["wt"], row["spawned_at"]))
        elif hc_status in ("idle", "done"):
            if not has_done and not merged and ahead > 0:
                if helpers_active(row["wt"]):
                    running_worker_slugs.append(slug + helpers_suffix(row["wt"], row["spawned_at"]))
                else:
                    running_idle_slugs.append(
                        f"{slug} (idle, no report{helpers_suffix(row['wt'], row['spawned_at'])})"
                    )

    worker_need_lines: list[str] = []
    if error_slugs:
        line = slug_list_line("worker error:", error_slugs)
        if line:
            worker_need_lines.append(line)
    if blocked_slugs:
        line = slug_list_line("worker blocked:", blocked_slugs)
        if line:
            worker_need_lines.append(line)
    if exited_slugs:
        line = slug_list_line("exited without a report:", exited_slugs)
        if line:
            worker_need_lines.append(line)
    if parked_fix_parts:
        line = slug_list_line("fix loop parked:", parked_fix_parts)
        if line:
            worker_need_lines.append(line)

    preview_lines: list[str] = []
    prev_out = run_cmd_lines(["timeout", "2", "previewctl", "list"], 2)
    for line in prev_out:
        if not line:
            continue
        if proj.lower() not in line.lower():
            continue
        preview_lines.append(f"preview: {trim100(line)}")
        if len(preview_lines) >= 2:
            break

    reminder_lines: list[str] = []
    rem_out = run_cmd_lines(["timeout", "2", "remind", "ls"], 2)
    for line in rem_out:
        if not line:
            continue
        if proj.lower() not in line.lower():
            continue
        reminder_lines.append(f"reminder: {trim100(line)}")

    needs_ledger.sort(key=lambda x: (x[0], x[1]))
    ledger_need_entries = [ln for _, _, ln in needs_ledger]
    running_ledger.sort(key=lambda x: x[0])
    parked_ledger.sort(key=lambda x: x[0])

    verified_entries = [entry for _, entry in sorted(verified_parts)]
    unverified_entries = [entry for _, entry in sorted(unverified_parts)]
    unmerged_line = unmerged_flag_line(
        [entry for _, entry in sorted(unmerged_parts)], unmerged_threshold_hours
    )
    merged_line = ""
    if merged_clean_slugs:
        merged_line = slug_list_line("merged and clean:", merged_clean_slugs) + " → /skill:close-all"

    running_entries: list[str] = []
    # Plan lines come first: a plan is what the lead acts on next.
    running_entries.extend(plan_lines(plans, unreadable_plans, root, plan_heads, cache))
    worker_bits = list(running_worker_slugs) + list(running_idle_slugs)
    if worker_bits:
        running_entries.append(join_by(", ", worker_bits))
    running_entries.extend(ln for _, ln in running_ledger)
    running_entries.extend(reminder_lines)

    parked_entries = [ln for _, ln in parked_ledger]

    stale_line = ""
    if ledger_newest > 0 and inbox_newest > ledger_newest:
        stale_line = "ledger may be behind the workers, reconcile"
    stale_kept = stale_line if stale_line and max_lines >= 5 else ""

    caps = allocate_section_caps(max_lines, (1 if stale_kept else 0) + (1 if unmerged_line else 0))
    dropped_worker = 0
    dropped_ledger = 0
    body: list[str] = []

    if unmerged_line:
        body.append(unmerged_line)
    if ledger_unreadable:
        body.append(f"ledger unreadable: {ledger_json_path(project_filter)}")

    has_any = bool(
        ledger_need_entries
        or worker_need_lines
        or verified_entries
        or merged_line
        or unverified_entries
        or running_entries
        or preview_lines
        or parked_entries
        or decided_items
    )
    if not has_any and not ledger_unreadable:
        print("nothing open")
        return

    if caps["needs"] and (ledger_need_entries or worker_need_lines):
        w_lines = list(worker_need_lines)
        slots = max(0, caps["needs"] - len(w_lines))
        led = list(ledger_need_entries)
        overflow = ""
        if len(led) > slots:
            keep = max(0, slots - 1)
            overflow = f"+{len(led) - keep} more ({LEDGER_HINT})"
            led = led[:keep]
        entries = led + w_lines
        if overflow:
            entries.append(overflow)
        needs_block = [f"NEEDS YOU: {entries[0]}"] + [f"  {e}" for e in entries[1:]]
        body.extend(needs_block[: max(caps["needs"], 1)])
    elif ledger_need_entries or worker_need_lines:
        dropped_ledger += len(ledger_need_entries)
        dropped_worker += len(worker_need_lines)

    pair_entries = bool(verified_entries or unverified_entries)
    if pair_entries:
        pair_lines, hidden = render_ready_pair(verified_entries, unverified_entries, caps["ready"])
        dropped_worker += hidden
        body.extend(pair_lines)
    if merged_line:
        # Its own line, never a sub-entry: several merged workers are one close-all call.
        body.append(merged_line)
    if preview_lines:
        # The previews belong next to the finished branches, not among the running work.
        if caps["ready"]:
            body.extend(preview_lines)
        else:
            dropped_worker += len(preview_lines)

    if caps["running"] and running_entries:
        run_block, hidden = cap_section("RUNNING", running_entries, caps["running"], WORKER_HINT)
        dropped_worker += hidden
        body.extend(run_block)
    elif running_entries:
        dropped_worker += len(running_entries)

    if caps["parked"] and parked_entries:
        park_block, hidden = cap_section("PARKED", parked_entries, caps["parked"], LEDGER_HINT)
        dropped_ledger += hidden
        body.extend(park_block)
    elif parked_entries:
        dropped_ledger += len(parked_entries)

    if caps["decided"] and decided_items:
        body.append(format_decided_line(decided_items))
    elif decided_items:
        dropped_ledger += 1

    # One overflow note at the end: the tail cut folds into the same count, never a second note.
    # A bigger --max-lines shows everything, ledger.sh render only the ledger items.
    dropped_total = dropped_worker + dropped_ledger
    hint = WORKER_HINT if dropped_worker else LEDGER_HINT
    note = f"+{dropped_total} more, run {hint}" if dropped_total else ""
    if stale_kept and len(body) + (1 if note else 0) < max_lines:
        body.append(stale_kept)
    if note:
        body.append(note)
    if len(body) > max_lines:
        removed = body[max_lines - 1:]
        hidden_now = dropped_total + len(removed) - (1 if note else 0)
        body = body[: max_lines - 1] + [f"+{hidden_now} more, run {hint}"]

    for line in body:
        print(line)


if __name__ == "__main__":
    main()
