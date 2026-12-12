#!/usr/bin/env python3
"""Fix loop with escalation behind ``fix.sh SLUG FINDINGS_FILE [--dry-run]``: one clean round.

The round is ``fix.round + 1`` in the worker state, taken under a ``flock`` on
``<state>/<slug>.json.lock`` so two leads can never send the same round twice. Who fixes it:

| round | who | how |
| --- | --- | --- |
| 1-2 | the worker itself, on its own role | ``tell.sh --file reviews/<slug>/fix-<n>.md`` |
| 3 | ``impl-sonnet`` on the same branch | ``spawn.sh --respawn --role impl-sonnet`` |
| 4 | ``complex`` on the same branch | ``spawn.sh --respawn --role complex`` |
| 5+ | nobody: park it and wake the lead | ``fix.parked``, a ledger ``need``, a ``failed`` event |

A round that was actually sent records ``fix.round`` and one history entry
``{round, role, at, findings, fromHead}``; ``fromHead`` is the worktree HEAD *before* the
round, so ``review-pack.sh`` reviews the fix diff on its own. The previous done marker and
verify result go away: the next ``report.sh done`` therefore re-runs verify on the new head.

A respawn brief is built from the pinned brief ``spawn.sh`` keeps as ``<slug>.base.md``, so
round 4 is base + round-4 findings rather than round 3 with round 4 stacked on it. The round
itself is recorded from the state as it stands *after* ``spawn.sh`` merged the new terminal
into it, never from the copy read before the respawn. That merge takes the same lock, so
``run_tool`` hands the held lock to the tool (``LEAD_STATE_LOCKED``): a child must not wait
for a lock its own caller owns.

Messaging goes through ``tell.sh`` only, never ``hc send``: a watcher terminal
(``lw-<slug>``, program python) must never receive a prompt. Every failure is one line
naming the fix and exits 2 (usage/state), 1 (the tool refused) or 3 (parked).
"""
from __future__ import annotations

import dataclasses
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Final

sys.path.insert(0, str(Path(__file__).resolve().parent))
import events  # noqa: E402
import review  # noqa: E402
import statepath  # noqa: E402

SKILL: Final = Path(__file__).resolve().parent.parent
SCRIPTS: Final = SKILL / "scripts"
LEDGER_PY: Final = Path(__file__).resolve().parent / "ledger.py"

MAX_ROUNDS: Final = 4
ESCALATION: Final[dict[int, str]] = {3: "impl-sonnet", 4: "complex"}
DEFAULT_ROLE: Final = "impl"
CHECK_FALLBACK: Final = "the work order's verify steps"
LEDGER_NEED_REC: Final = "revert the slice and re-scope it"
TOOL_TIMEOUT: Final = 600
# The state lock this process holds, exported to the tools it runs inside it (see run_tool).
LOCK_ENV: Final = "LEAD_STATE_LOCKED"
GIT_TIMEOUT: Final = 30
USAGE: Final = "usage: fix.sh SLUG FINDINGS_FILE [--dry-run]"


class FixError(Exception):
    """One-line reason that names the fix; exit 2."""


class ParkedError(FixError):
    """The worker already used its four fix rounds; exit 3."""


class ToolError(Exception):
    """The refusal line of tell.sh/spawn.sh, printed as-is; exit 1."""


@dataclasses.dataclass(frozen=True)
class Args:
    slug: str
    findings: str
    dry_run: bool


# --- state -------------------------------------------------------------------


def state_path(root: Path, slug: str) -> Path:
    return Path(root) / f"{slug}.json"


def spawn_sh() -> Path:
    """``LEAD_SPAWN_SH`` lets a test (or a plan run) point the respawn at another spawner."""
    raw = os.environ.get("LEAD_SPAWN_SH")
    return Path(raw).expanduser() if raw else SCRIPTS / "spawn.sh"


def lock_path(root: Path, slug: str) -> Path:
    return Path(root) / f"{slug}.json.lock"


def load_state(root: Path, slug: str) -> dict[str, object]:
    path = state_path(root, slug)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as err:
        raise FixError(f"no worker state for {slug} ({path}); check the slug (status.sh --all)") from err
    except OSError as err:
        raise FixError(f"worker state {path} is unreadable ({err.strerror or err}); fix.sh needs it to count rounds") from err
    try:
        data = json.loads(text)
    except ValueError as err:
        raise FixError(f"worker state {path} is not valid JSON; repair it before another fix round") from err
    if not isinstance(data, dict):
        raise FixError(f"worker state {path} is not a JSON object; repair it before another fix round")
    return data


def save_state(path: Path, state: Mapping[str, object]) -> None:
    """Atomic, guarded rewrite of the whole (already merged) state object."""
    statepath.guard_write(path)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@contextmanager
def state_lock(path: Path) -> Iterator[None]:
    """Hold the round lock for the whole run: one writer per worker state."""
    statepath.guard_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def fix_state(state: Mapping[str, object]) -> dict[str, object]:
    fix = state.get("fix")
    return dict(fix) if isinstance(fix, dict) else {}


def current_round(fix: Mapping[str, object]) -> int:
    number = fix.get("round")
    return number if isinstance(number, int) and not isinstance(number, bool) and number >= 0 else 0


def history_of(fix: Mapping[str, object]) -> list[object]:
    history = fix.get("history")
    return list(history) if isinstance(history, list) else []


def worker_role(state: Mapping[str, object]) -> str:
    role = state.get("role")
    return role if isinstance(role, str) and role.strip() else DEFAULT_ROLE


def check_of(state: Mapping[str, object]) -> str:
    """The brief's ``check`` command, or the wording a header-less worker still understands."""
    header = state.get("header")
    if isinstance(header, dict):
        check = header.get("check")
        if isinstance(check, str) and check.strip():
            return check.strip()
    return CHECK_FALLBACK


def worktree_of(state: Mapping[str, object], slug: str) -> str:
    worktree = state.get("worktreePath")
    if not isinstance(worktree, str) or not worktree:
        raise FixError(f"worker state for {slug} has no worktreePath; close.sh {slug} and spawn it again")
    return worktree


def base_sha_of(state: Mapping[str, object], slug: str) -> str:
    sha = state.get("baseSha")
    if not isinstance(sha, str) or not events.SHA_RE.fullmatch(sha):
        raise FixError(f"worker state for {slug} has no pinned baseSha; a respawn continues that base (close.sh {slug} and spawn it again)")
    return sha


def read_pinned_brief(state: Mapping[str, object], slug: str) -> str:
    """The pristine pinned brief: the ``<slug>.base.md`` a respawn keeps, else the state's brief."""
    pinned = state.get("brief")
    if not isinstance(pinned, str) or not pinned:
        raise FixError(f"worker state for {slug} has no pinned brief; a respawn sends that brief (close.sh {slug} and spawn it again)")
    # spawn.sh --respawn keeps the original brief as <slug>.base.md: round 4 is then that base
    # plus round-4 findings, never base + round 3 + round 4.
    path = Path(pinned)
    base = path.parent / f"{slug}.base.md"
    chosen = base if base.is_file() else path
    try:
        with open(chosen, encoding="utf-8", newline="") as handle:
            return handle.read()
    except OSError as err:
        raise FixError(f"pinned brief {chosen} is unreadable ({err.strerror or err}); restore it or close.sh {slug} and spawn it again") from err


# --- inputs ------------------------------------------------------------------


def read_findings(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as err:
        raise FixError(f"findings file {path} does not exist; write the accepted findings there first") from err
    except UnicodeDecodeError as err:
        raise FixError(f"findings file {path} is not UTF-8 text; save it as UTF-8") from err
    except OSError as err:
        raise FixError(f"findings file {path} is unreadable ({err.strerror or err}); check permissions") from err
    if not text.strip():
        raise FixError(f"findings file {path} is empty; write the accepted findings first")
    return text


def worktree_head(worktree: str) -> str:
    """HEAD of the worktree before the round: review-pack diffs the fix from here."""
    try:
        out = subprocess.run(["git", "-C", worktree, "rev-parse", "HEAD"],
                             capture_output=True, text=True, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as err:
        raise FixError(f"could not read HEAD in {worktree} ({err}); check the worktree before a fix round") from err
    sha = out.stdout.strip()
    if out.returncode != 0 or not events.SHA_RE.fullmatch(sha):
        raise FixError(f"could not read HEAD in {worktree}; check the worktree before a fix round")
    return sha


def pick_model(role: str) -> str:
    try:
        out = subprocess.run([str(SCRIPTS / "pick-model.sh"), role],
                             capture_output=True, text=True, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as err:
        raise FixError(f"could not run pick-model.sh ({err}); roles.conf must name a model for role {role}") from err
    model = out.stdout.strip()
    if out.returncode != 0 or not model:
        first = next((line.strip() for line in out.stderr.splitlines() if line.strip()),
                     f"pick-model.sh could not resolve role {role}")
        raise FixError(f"{first}; roles.conf must name a model for role {role}")
    return model


def role_for_round(number: int, state: Mapping[str, object]) -> str:
    """Rounds 1-2 keep the worker (and its role); 3-4 hand the same branch to a stronger model."""
    return ESCALATION.get(number, worker_role(state))


# --- messages ----------------------------------------------------------------


def tell_message(number: int, findings: str, check: str) -> str:
    return (
        f"Fix round {number}/{MAX_ROUNDS} from the lead. "
        "Fix ONLY these accepted review findings, commit, "
        f"run the brief's check ({check}), then run report.sh done \"<one line>\" as your last action. "
        "Do not start other work.\n\n"
        + findings
    )


def respawn_message(pinned_brief: str, number: int, role: str, base_sha: str, findings: str) -> str:
    return (
        pinned_brief
        + f"\n\n## Fix round {number}/{MAX_ROUNDS} (respawned on {role})\n"
        + "An earlier worker could not fix these accepted findings. You continue on the same branch: "
        + f"read `git log --oneline {base_sha}..HEAD` first, then fix ONLY these, commit, run the check, "
        + "and report.sh done.\n\n"
        + findings
    )


def write_text(path: Path, text: str) -> Path:
    """Atomic, guarded write of one message/brief file under the reviews dir."""
    statepath.guard_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def run_tool(argv: Sequence[str], *, lock: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run tell.sh/spawn.sh to the end; a non-zero exit is the caller's to turn into a refusal.

    ``lock`` is the worker state lock this process already holds: ``spawn.sh --respawn`` merges
    that state itself (``lib.sh update_worker_state``), and a child must not wait for a lock its
    own ancestor owns. ``lib.sh`` skips the flock when ``LOCK_ENV`` names that exact lock file.
    """
    name = Path(argv[0]).name
    env = dict(os.environ, **{LOCK_ENV: str(lock)}) if lock is not None else None
    try:
        return subprocess.run(list(argv), capture_output=True, text=True, timeout=TOOL_TIMEOUT,
                              env=env)
    except subprocess.TimeoutExpired as err:
        raise ToolError(f"error: {name} did not finish in {TOOL_TIMEOUT}s; inspect the worker terminal before retrying") from err
    except (OSError, subprocess.SubprocessError) as err:
        raise ToolError(f"error: could not run {name} ({err}); check that {SKILL} is intact") from err


def refusal(argv: Sequence[str], out: subprocess.CompletedProcess[str]) -> ToolError:
    """That tool's own one-line refusal, from its stderr (or stdout) and its exit code."""
    name = Path(argv[0]).name
    output = out.stderr if out.stderr.strip() else out.stdout
    first = next((line.strip() for line in output.splitlines() if line.strip()), "")
    return ToolError(first or f"error: {name} failed (exit {out.returncode}); run it by hand for the reason")


# --- ledger and events (best effort, never fatal) ----------------------------


def ledger_project(state: Mapping[str, object]) -> str | None:
    project = state.get("ledgerProject")
    if isinstance(project, str) and project:
        return project
    repo = state.get("repoRoot")
    return Path(repo).name if isinstance(repo, str) and repo else None


def ledger(state: Mapping[str, object], *args: str) -> None:
    """Skipped silently when the project has no ledger file (same rule as report.py)."""
    project = ledger_project(state)
    if not project:
        return
    directory = Path(os.environ.get("LEDGER_DIR") or Path.home() / ".pi/agent/state/ledger").expanduser()
    if not (directory / f"{project}.json").is_file():
        return
    try:
        subprocess.run([sys.executable, str(LEDGER_PY), "--project", project, *args],
                       capture_output=True, text=True, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        pass


def emit(root: Path, slug: str, kind: str, summary: str) -> None:
    """One watcher event; a failure here is a note, never a lost round."""
    raw = events.from_state(root, slug, kind, summary[: events.LIMITS["summary"]],
                            source=events.Source.WATCHER.value)
    try:
        events.submit(root, raw)
    except (events.EventError, OSError) as err:
        print(f"note: could not record the watcher event ({err})", file=sys.stderr)


# --- rounds ------------------------------------------------------------------


def record_round(root: Path, slug: str, *, number: int, role: str,
                 findings: str, from_head: str) -> Path:
    """Copy the findings, append history, advance fix.round and drop the stale pass markers."""
    directory = review.slug_dir(review.reviews_root(), slug)
    findings_copy = write_text(directory / f"findings-{number}.md", findings)
    # A respawn's spawn.sh merges its new terminal/role/model/brief into the same state file
    # before returning; re-read it under the round lock so only the fix key is written back.
    state = load_state(root, slug)
    fix = fix_state(state)
    history = history_of(fix)
    history.append({
        "round": number,
        "role": role,
        "at": int(time.time()),
        "findings": str(findings_copy),
        "fromHead": from_head,
    })
    fix["round"] = number
    fix["parked"] = False
    fix["history"] = history
    state["fix"] = fix
    save_state(state_path(root, slug), state)
    # The next report.sh done must verify the new head; review-pack diffs from fromHead.
    for stale in (root / "done" / f"{slug}.json", root / "verify" / f"{slug}.json"):
        try:
            statepath.guard_write(stale)
            stale.unlink(missing_ok=True)
        except OSError:
            pass  # cleanup never masks the round
    ledger(state, "add", "running", f"worker {slug} fix round {number}", "--ref", slug)
    emit(root, slug, events.Kind.PROGRESS.value, f"fix round {number}/{MAX_ROUNDS} ({role})")
    return findings_copy


def park(root: Path, slug: str, state: dict[str, object]) -> int:
    """No send at all: four rounds are spent. Park, tell the founder, wake the lead."""
    fix = fix_state(state)
    fix["parked"] = True
    state["fix"] = fix
    save_state(state_path(root, slug), state)
    ledger(state, "add", "need", f"{slug}: failed {MAX_ROUNDS} fix rounds",
           "--rec", LEDGER_NEED_REC, "--ref", slug)
    emit(root, slug, events.Kind.FAILED.value, f"fix: parked after {MAX_ROUNDS} rounds; revert or re-scope {slug}")
    print(f"parked {slug} after {MAX_ROUNDS} fix rounds; ledger need added")
    return 3


def dry_run_lines(slug: str, state: Mapping[str, object], number: int, findings: str) -> list[str]:
    """What the round would do, without touching the state, the reviews and the worker."""
    directory = review.slug_dir(review.reviews_root(), slug)
    if number > MAX_ROUNDS:
        return [f"dry-run: fix round {number} for {slug}: would park it after {MAX_ROUNDS} rounds"
                " (fix.parked, a ledger need, a failed event)"]
    role = role_for_round(number, state)
    model = pick_model(role)
    message = directory / f"fix-{number}.md"
    if number in ESCALATION:
        target = (f"{spawn_sh()} --respawn --slug {slug} --brief {message} --role {role}")
    else:
        target = f"{SCRIPTS / 'tell.sh'} {slug} --file {message}"
    return [f"dry-run: fix round {number}/{MAX_ROUNDS} for {slug}, role {role} ({model})",
            f"dry-run: target: {target}",
            f"dry-run: findings: {len(findings)} bytes would go to {message}"]


def run(slug: str, findings_file: str, *, dry_run: bool) -> int:
    if not events.SLUG_RE.fullmatch(slug):
        raise FixError(f"invalid slug '{slug}' (kebab-case, max 16); {USAGE}")
    root = events.state_dir()
    findings = read_findings(Path(findings_file))
    if dry_run:
        state = load_state(root, slug)
        fix = fix_state(state)
        if fix.get("parked") is True:
            raise ParkedError(f"{slug} is parked after {MAX_ROUNDS} fix rounds; see the ledger")
        for line in dry_run_lines(slug, state, current_round(fix) + 1, findings):
            print(line)
        return 0

    lock = lock_path(root, slug)
    with state_lock(lock):
        state = load_state(root, slug)
        fix = fix_state(state)
        if fix.get("parked") is True:
            raise ParkedError(f"{slug} is parked after {MAX_ROUNDS} fix rounds; see the ledger")
        number = current_round(fix) + 1
        if number > MAX_ROUNDS:
            return park(root, slug, state)
        role = role_for_round(number, state)
        model = pick_model(role)
        worktree = worktree_of(state, slug)
        from_head = worktree_head(worktree)
        directory = review.slug_dir(review.reviews_root(), slug)
        message_path = directory / f"fix-{number}.md"
        if number in ESCALATION:
            base_sha = base_sha_of(state, slug)
            pinned_brief = read_pinned_brief(state, slug)
            write_text(message_path, respawn_message(pinned_brief, number, role, base_sha, findings))
            respawn = [str(spawn_sh()), "--respawn", "--slug", slug,
                       "--brief", str(message_path), "--role", role]
            out = run_tool(respawn, lock=lock)
            if out.returncode != 0:
                # spawn.sh merges the new terminal before it prompts and waits for ready: a
                # changed terminal means the new Pi exists, so the round was sent even though
                # spawn.sh reported a problem. Only a state that never moved is a real refusal.
                new_terminal = load_state(root, slug).get("terminal")
                if new_terminal == state.get("terminal"):
                    raise refusal(respawn, out)
                record_round(root, slug, number=number, role=role, findings=findings, from_head=from_head)
                print(f"fix round {number}/{MAX_ROUNDS} for {slug}: respawned on {role} but spawn.sh"
                      f" reported a problem; inspect hc read {new_terminal} before retrying",
                      file=sys.stderr)
                return 1
            line = f"fix round {number}/{MAX_ROUNDS} for {slug}: respawned on {role} ({model})"
        else:
            write_text(message_path, tell_message(number, findings, check_of(state)))
            told = [str(SCRIPTS / "tell.sh"), slug, "--file", str(message_path)]
            out = run_tool(told, lock=lock)
            if out.returncode != 0:
                raise refusal(told, out)
            line = f"fix round {number}/{MAX_ROUNDS} for {slug}: sent to the worker ({role})"
        record_round(root, slug, number=number, role=role, findings=findings, from_head=from_head)
    print(line)
    return 0


def parse(argv: Sequence[str]) -> Args:
    """Two positionals plus --dry-run; a usage problem stays one line, not argparse's block."""
    args = list(argv)
    dry_run = False
    if "--dry-run" in args:
        args.remove("--dry-run")
        dry_run = True
    if len(args) != 2 or any(arg.startswith("-") for arg in args):
        raise FixError(USAGE)
    slug, findings = args
    return Args(slug=slug, findings=findings, dry_run=dry_run)


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if any(arg in ("-h", "--help") for arg in raw):
        print(USAGE)
        return 0
    try:
        args = parse(raw)
    except FixError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    try:
        return run(args.slug, args.findings, dry_run=args.dry_run)
    except ParkedError as err:
        print(f"error: {err}", file=sys.stderr)
        return 3
    except ToolError as err:
        print(str(err), file=sys.stderr)
        return 1
    except (FixError, OSError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
