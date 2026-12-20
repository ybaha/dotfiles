#!/usr/bin/env python3
"""Verify a worker's worktree before its "done" is trusted: ``verify.sh SLUG``.

Four checks, each one line of reason when it fails: commits ahead of the pinned base (only
``code`` work needs them; ``research`` and ``review`` may commit and may skip the check), a
clean tree, every changed path inside the brief's ``files`` globs, and the brief's ``check``
command run once in the worktree under a timeout. A worker whose state carries no brief
header (spawned before headers existed) is never verified: the commit, files and check gates
do not apply to it, its result says ``limited`` with one reason, and the run exits 0 without
a ``failed`` event.

Exit 0 verified or unverified, 1 failed, 2 usage or state error. The result lands atomically
in ``W/verify/<slug>.json`` (schema ``../schemas/verify-result.v1.json``) with the check
output tail in ``W/verify/<slug>.log``; a ``progress`` event confirms it and a
``failed`` event wakes the lead. Runs are serialised per slug by a flock, so the
detached run that ``report.sh done`` starts and a lead's manual run never overlap; a
``--bg`` run that finds the lock busy drops ``W/verify/<slug>.rerun``, and the run holding
the lock reads that flag again after releasing it, repeating the checks when the head moved
in the meantime.

CLI: ``verify.py SLUG [--timeout SEC] [--bg]``
"""
from __future__ import annotations

import argparse
import dataclasses
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

sys.path.insert(0, str(Path(__file__).resolve().parent))
import brief  # noqa: E402
import events  # noqa: E402
import statepath  # noqa: E402

VERSION: Final = 1
DEFAULT_TIMEOUT: Final = 900
REASON_MAX: Final = 160
OUTSIDE_MAX: Final = 50
MAIN_WRITE_MAX: Final = 5
MAIN_WRITE_REASON: Final = "wrote into the main checkout instead of its worktree"
KNOWN_FAILING_RELPATH: Final = ".herdr/known-failing.txt"
KNOWN_FAILING_TAIL_LINES: Final = 30
LOG_TAIL: Final = 60
KILL_GRACE: Final = 5
RUNNING_SUFFIX: Final = ".running"
RERUN_SUFFIX: Final = ".rerun"
SIGTERM_EXIT: Final = 143
NO_HEADER_REASON: Final = "no brief header: not verified"
MAX_PASSES: Final = 2  # checks per run: the first pass plus the one a queued rerun can add
KINDS: Final[tuple[str, ...]] = tuple(item.value for item in brief.Kind)
# The verifier runs next to a lead that commits and merges: a git call that takes index.lock (status
# refreshes the index) can make that commit fail. Optional locks off, as lib/where.py does.
GIT_ENV: Final[dict[str, str]] = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}


class VerifyError(ValueError):
    """One-line reason that names the fix."""


class AlreadyRunning(Exception):
    """Another verify holds this slug's lock (``--bg`` gives up instead of waiting)."""


@dataclasses.dataclass(frozen=True)
class CheckRun:
    cmd: str
    rc: int | None
    timed_out: bool
    secs: float
    baseline: bool = False


@dataclasses.dataclass(frozen=True)
class VerifyResult:
    v: int
    slug: str
    ok: bool
    at: float
    head: str
    base: str
    ahead: int
    dirty: int
    kind: str
    limited: bool
    outside: tuple[str, ...]
    check: CheckRun | None
    reasons: tuple[str, ...]


FIELDS: Final[tuple[str, ...]] = tuple(field.name for field in dataclasses.fields(VerifyResult))
CHECK_FIELDS: Final[tuple[str, ...]] = tuple(field.name for field in dataclasses.fields(CheckRun))


# --- (de)serialisation --------------------------------------------------------


def to_dict(result: VerifyResult) -> dict[str, object]:
    """JSON-ready result: tuples as lists, the check run nested."""
    data: dict[str, object] = {}
    for name in FIELDS:
        value = getattr(result, name)
        if isinstance(value, tuple):
            data[name] = list(value)
        elif isinstance(value, CheckRun):
            data[name] = {
                "cmd": value.cmd,
                "rc": value.rc,
                "timed_out": value.timed_out,
                "secs": value.secs,
                "baseline": value.baseline,
            }
        else:
            data[name] = value
    return data


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _number(raw: Mapping[str, object], name: str) -> float:
    value = raw[name]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    return float(value)


def _int_at_least_zero(raw: Mapping[str, object], name: str) -> int:
    value = raw[name]
    if not _is_int(value) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be an integer >= 0")
    return value


def _text(raw: Mapping[str, object], name: str) -> str:
    value = raw[name]
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    return value


def _flag(raw: Mapping[str, object], name: str) -> bool:
    value = raw[name]
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be true or false")
    return value


def _strings(raw: Mapping[str, object], name: str) -> tuple[str, ...]:
    value = raw[name]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{name} must be a list of strings")
    return tuple(value)


def _check_from_dict(raw: object) -> CheckRun | None:
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise ValueError("check must be an object or null")
    unknown = sorted(str(key) for key in raw if key not in CHECK_FIELDS)
    if unknown:
        raise ValueError(f"check has unknown field(s): {', '.join(unknown)}")
    missing = [name for name in CHECK_FIELDS if name not in raw and name != "baseline"]
    if missing:
        raise ValueError(f"check is missing field(s): {', '.join(missing)}")
    baseline = raw.get("baseline", False)
    if not isinstance(baseline, bool):
        raise ValueError("check.baseline must be true or false")
    rc_raw = raw["rc"]
    rc: int | None = None
    if rc_raw is not None:
        if not _is_int(rc_raw) or not isinstance(rc_raw, int):
            raise ValueError("check.rc must be an integer or null")
        rc = rc_raw
    return CheckRun(
        cmd=_text(raw, "cmd"),
        rc=rc,
        timed_out=_flag(raw, "timed_out"),
        secs=_number(raw, "secs"),
        baseline=baseline,
    )


def from_dict(raw: object) -> VerifyResult:
    """Strict reader: unknown, missing or wrongly typed fields raise ``ValueError``."""
    if not isinstance(raw, Mapping):
        raise ValueError("verify result must be a JSON object")
    unknown = sorted(str(key) for key in raw if key not in FIELDS)
    if unknown:
        raise ValueError(f"unknown field(s): {', '.join(unknown)}")
    missing = [name for name in FIELDS if name not in raw]
    if missing:
        raise ValueError(f"missing field(s): {', '.join(missing)}")
    version = raw["v"]
    if not _is_int(version) or version != VERSION:
        raise ValueError(f"v must be {VERSION}")
    kind = _text(raw, "kind")
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    return VerifyResult(
        v=VERSION,
        slug=_text(raw, "slug"),
        ok=_flag(raw, "ok"),
        at=_number(raw, "at"),
        head=_text(raw, "head"),
        base=_text(raw, "base"),
        ahead=_int_at_least_zero(raw, "ahead"),
        dirty=_int_at_least_zero(raw, "dirty"),
        kind=kind,
        limited=_flag(raw, "limited"),
        outside=_strings(raw, "outside"),
        check=_check_from_dict(raw["check"]),
        reasons=_strings(raw, "reasons"),
    )


# --- state, git, files --------------------------------------------------------


def _verify_dir(root: Path) -> Path:
    return Path(root) / "verify"


def result_path(root: Path, slug: str) -> Path:
    return _verify_dir(root) / f"{slug}.json"


def log_path(root: Path, slug: str) -> Path:
    return _verify_dir(root) / f"{slug}.log"


def _lock_path(root: Path, slug: str) -> Path:
    return _verify_dir(root) / f"{slug}.lock"


def _running_path(root: Path, slug: str) -> Path:
    return _verify_dir(root) / f"{slug}{RUNNING_SUFFIX}"


def _state(root: Path, slug: str) -> dict[str, object]:
    if not events.SLUG_RE.match(slug) or len(slug) > events.LIMITS["slug"]:
        raise VerifyError(f"invalid slug '{slug}'; kebab-case, max {events.LIMITS['slug']} chars")
    state = events.load_state(root, slug)
    if not state:
        raise VerifyError(f"no worker state for '{slug}'; check the slug (status.sh --all)")
    return state


def _worktree(state: Mapping[str, object], slug: str) -> str:
    raw = state.get("worktreePath")
    worktree = raw if isinstance(raw, str) and raw else ""
    if not worktree or not Path(worktree).is_dir():
        raise VerifyError(
            f"worktree of '{slug}' is missing ({worktree or 'no worktreePath in the state'});"
            f" close.sh {slug} removes the stale registration"
        )
    return worktree


def _git(worktree: str, *args: str) -> str | None:
    """Stripped stdout of a git command, or None when it failed."""
    try:
        done = subprocess.run(
            ["git", "-C", worktree, *args], capture_output=True, text=True, timeout=120, env=GIT_ENV
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _git_raw(worktree: str, *args: str) -> str | None:
    try:
        done = subprocess.run(["git", "-C", worktree, *args], capture_output=True, timeout=120, env=GIT_ENV)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


def resolve_base(state: Mapping[str, object], worktree: str, slug: str) -> str:
    """The pinned ``baseSha``, else the merge base of the state's base branch and HEAD."""
    pinned = state.get("baseSha")
    if isinstance(pinned, str) and brief.BASE_RE.match(pinned):
        return pinned
    raw = state.get("base")
    ref = raw if isinstance(raw, str) and raw else "master"
    merge_base = _git(worktree, "merge-base", ref, "HEAD")
    if not merge_base or not brief.BASE_RE.match(merge_base):
        raise VerifyError(
            f"cannot find the merge base of {ref} and HEAD for '{slug}' in {worktree};"
            f" check that the branch {ref} exists"
        )
    return merge_base


def dirty_paths(worktree: str, *, untracked_all: bool = False) -> list[str]:
    """Changed paths, minus the ``.herdr-*`` labels and ``.changelog/pending.md`` (as lib.sh does).

    ``-z`` gives NUL-separated entries, so a path with a space, a quote or non-ASCII characters
    arrives verbatim instead of quoted and split. Each entry opens with the two status columns
    and a space (``XY path``), and a rename or copy carries its original path as the next field:
    the entry's own path is the one recorded. ``untracked_all`` (
    ``-uall``) expands an untracked directory into its files, so a glob like ``src/*.py`` can match
    what sits inside it.
    """
    args = ["status", "--porcelain", "-z"] + (["-uall"] if untracked_all else [])
    raw = _git_raw(worktree, *args)
    if raw is None:
        raise VerifyError(f"cannot read git status in {worktree}; check the worktree")
    fields = raw.split("\0")
    paths: list[str] = []
    index = 0
    while index < len(fields):
        entry = fields[index]
        index += 1
        if len(entry) < 4:
            continue  # the empty tail, not an entry with a path
        if "R" in entry[:2] or "C" in entry[:2]:
            index += 1  # the original path of the rename or copy follows as its own field
        path = entry[3:]
        if path.startswith(".herdr-") or path == ".changelog/pending.md":
            continue
        paths.append(path)
    return paths


def changed_paths(worktree: str, base: str) -> list[str]:
    """Every path the commits after ``base`` touch; a rename shows both of its names."""
    raw = _git_raw(worktree, "diff", "-z", "--name-only", "--no-renames", f"{base}..HEAD")
    if raw is None:
        raise VerifyError(f"cannot diff {base[:7]}..HEAD in {worktree}; check the worktree")
    return [path for path in raw.split("\0") if path]


def main_checkout_reasons(state: Mapping[str, object], worktree: str, header: brief.BriefHeader) -> list[str]:
    """One reason when the main checkout holds dirty or untracked paths the brief's files cover.

    A worker that follows an absolute path out of its brief edits the live checkout instead of its
    worktree: its own tree stays clean and every check here would pass. Only paths matching the
    brief's globs count, so unrelated dirt in the main checkout is not the worker's fault; a brief
    without ``files`` has nothing to compare and skips the check.

    Paths the main checkout already carried when this worker was spawned
    (``mainDirtyAtSpawn``, recorded by ``spawn.sh``) were there before it: the lead's own work in
    progress or another worker's leftovers, never this worker's leak. A state without the key (a
    worker spawned before it existed) starts from an empty set.
    """
    if not header.files:
        return []
    raw = state.get("repoRoot")
    repo = raw if isinstance(raw, str) and raw else ""
    if not repo or not Path(repo).is_dir():
        return []
    if Path(repo).resolve() == Path(worktree).resolve():
        return []
    baseline = state.get("mainDirtyAtSpawn")
    known = {item for item in baseline if isinstance(item, str)} if isinstance(baseline, list) else set()
    try:
        dirty = dirty_paths(repo, untracked_all=True)
    except VerifyError:
        return []  # an unreadable main checkout is not this worker's failure
    leaked = [
        path
        for path in dirty
        if path not in known and any(brief.glob_match(path, glob) for glob in header.files)
    ]
    if not leaked:
        return []
    # Not clipped: the point is the paths, and five repo-relative ones are short enough.
    return [f"{MAIN_WRITE_REASON}: {', '.join(leaked[:MAIN_WRITE_MAX])}"]


def header_of(state: Mapping[str, object]) -> brief.BriefHeader | None:
    """The pinned brief header from the state file; ``None`` when there is none (limited verify)."""
    raw = state.get("header")
    if not isinstance(raw, Mapping):
        return None
    files, blocked = raw.get("files"), raw.get("blocked_by")
    try:
        kind = brief.Kind(str(raw.get("kind") or brief.Kind.CODE.value))
    except ValueError:
        kind = brief.Kind.CODE
    return brief.BriefHeader(
        slug=str(raw.get("slug") or ""),
        base=str(raw.get("base") or ""),
        files=tuple(str(item) for item in files) if isinstance(files, list) else (),
        check=str(raw.get("check") or ""),
        blocked_by=tuple(str(item) for item in blocked) if isinstance(blocked, list) else (),
        group=str(raw.get("group") or ""),
        role=str(raw.get("role") or ""),
        kind=kind,
    )


# --- the check command --------------------------------------------------------


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _last_non_empty(text: str) -> str:
    for line in reversed(text.splitlines()):
        if line.strip():
            return line.strip()
    return ""


def known_failing_path(state: Mapping[str, object], worktree: str) -> Path | None:
    """``<repo>/.herdr/known-failing.txt`` in the state's repoRoot, or None.

    The worker's own worktree is never consulted (a worker could whitelist its own failures by
    committing the file there): a missing, non-directory or same-as-worktree repoRoot yields None.
    """
    raw = state.get("repoRoot")
    repo = raw if isinstance(raw, str) and raw else ""
    if not repo or not Path(repo).is_dir():
        return None
    if Path(repo).resolve() == Path(worktree).resolve():
        return None
    path = Path(repo) / KNOWN_FAILING_RELPATH
    if not path.is_file() or path.is_symlink():
        return None
    return path


def load_known_failing(path: Path | None) -> list[str]:
    """One ``<exact command> :: <regex>`` entry per line; blank lines and ``#`` comments ignored."""
    if path is None:
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [line.strip() for line in lines if line.strip() and not line.strip().startswith("#")]


def known_failing_match(entries: Sequence[str], cmd: str, output: str) -> bool:
    """True when a baseline entry names ``cmd`` exactly and its regex matches the output tail.

    Entries are ``<exact command> :: <regex>``. The regex (``re.search``; an entry whose regex
    does not compile is ignored) must match within the last ``KNOWN_FAILING_TAIL_LINES``
    non-empty lines, so a regression that changes the failure summary fails verify again.
    """
    tail = [line for line in output.splitlines() if line.strip()][-KNOWN_FAILING_TAIL_LINES:]
    for entry in entries:
        command, sep, pattern_text = entry.partition(" :: ")
        if not sep or command.strip() != cmd:
            continue
        try:
            pattern = re.compile(pattern_text)
        except re.error:
            continue
        if any(pattern.search(line) for line in tail):
            return True
    return False


def write_log(path: Path, text: str) -> None:
    """The last ``LOG_TAIL`` lines of one check run; the reason line points here."""
    lines = text.splitlines()[-LOG_TAIL:]
    statepath.guard_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


def _close_pipes(proc: subprocess.Popen[bytes]) -> None:
    """Give up on the pipes of a check that would not die; the result still gets what was read."""
    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


def run_check(cmd: str, worktree: str, timeout: float, log: Path) -> tuple[CheckRun, str]:
    """Run the brief's check in the worktree; on timeout the whole process group dies.

    While it runs, SIGTERM (``timeout`` killing verify.py) takes the check's group down too,
    so no orphaned check keeps running after its verifier is gone.
    """
    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            ["bash", "-c", cmd],
            cwd=worktree,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except OSError as err:
        raise VerifyError(f"cannot run the check '{cmd}': {err.strerror}") from err

    def _on_term(signum: int, frame: object) -> None:
        _kill_group(proc)
        raise SystemExit(SIGTERM_EXIT)

    previous = signal.signal(signal.SIGTERM, _on_term)
    timed_out = False
    try:
        output, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_group(proc)
        try:
            output, _ = proc.communicate(timeout=KILL_GRACE)
        except subprocess.TimeoutExpired as stuck:
            output = stuck.output or b""
            _close_pipes(proc)
            try:
                proc.wait(timeout=KILL_GRACE)
            except subprocess.SubprocessError:
                pass
    finally:
        signal.signal(signal.SIGTERM, previous)
    secs = round(time.monotonic() - started, 3)
    text = output.decode("utf-8", "replace")
    write_log(log, text)
    rc = None if timed_out else proc.returncode
    return CheckRun(cmd=cmd, rc=rc, timed_out=timed_out, secs=secs), text


# --- the checks ---------------------------------------------------------------


def _commit_reasons(kind: brief.Kind, ahead: int, base: str, reasons: list[str]) -> None:
    """Only ``code`` work owes commits; research and review neither require nor forbid them."""
    if kind is brief.Kind.CODE and ahead <= 0:
        reasons.append(f"no commits ahead of base {base[:7]}; commit your work")


def inspect(root: Path, slug: str, state: Mapping[str, object], worktree: str, timeout: float) -> VerifyResult:
    """Collect every failing reason into one result; nothing raises for a failed check.

    A state without a brief header is not failed either: the commit, files and check gates are
    skipped, the dirty count is still recorded, and one reason says the worker is unverified.
    """
    header = header_of(state)
    kind = header.kind if header is not None else brief.Kind.CODE
    base = resolve_base(state, worktree, slug)
    head = _git(worktree, "rev-parse", "HEAD")
    if not head:
        raise VerifyError(f"cannot read HEAD in {worktree}; check the worktree")
    ahead_text = _git(worktree, "rev-list", "--count", f"{base}..HEAD")
    if ahead_text is None or not ahead_text.isdigit():
        raise VerifyError(f"cannot count the commits after {base[:7]} in {worktree}; check the worktree")
    ahead = int(ahead_text)
    dirty = dirty_paths(worktree)
    if header is None:
        return VerifyResult(
            v=VERSION,
            slug=slug,
            ok=False,
            at=round(time.time(), 3),
            head=head,
            base=base,
            ahead=ahead,
            dirty=len(dirty),
            kind=kind.value,
            limited=True,
            outside=(),
            check=None,
            reasons=(NO_HEADER_REASON,),
        )
    reasons: list[str] = []
    _commit_reasons(kind, ahead, base, reasons)
    if dirty:
        reasons.append(
            clip(f"{len(dirty)} uncommitted files (e.g. {dirty[0]}); commit or remove them", REASON_MAX)
        )
    changed = changed_paths(worktree, base)
    unmatched = [path for path in changed if not any(brief.glob_match(path, glob) for glob in header.files)]
    outside = tuple(unmatched[:OUTSIDE_MAX])
    if unmatched:
        reasons.append(
            clip(
                f"{len(unmatched)} files outside the brief's files (e.g. {', '.join(unmatched[:2])})",
                REASON_MAX,
            )
        )
    reasons.extend(main_checkout_reasons(state, worktree, header))
    check: CheckRun | None = None
    if header.check:
        check, output = run_check(header.check, worktree, timeout, log_path(root, slug))
        if check.timed_out:
            reasons.append(f"check timed out after {timeout:g} s")
        elif check.rc != 0:
            entries = load_known_failing(known_failing_path(state, worktree))
            if known_failing_match(entries, header.check, output):
                check = dataclasses.replace(check, baseline=True)
            else:
                reasons.append(clip(f"check failed (rc {check.rc}): {_last_non_empty(output) or 'no output'}", REASON_MAX))
    return VerifyResult(
        v=VERSION,
        slug=slug,
        ok=not reasons,
        at=round(time.time(), 3),
        head=head,
        base=base,
        ahead=ahead,
        dirty=len(dirty),
        kind=kind.value,
        limited=header is None,
        outside=outside,
        check=check,
        reasons=tuple(reasons),
    )


# --- result files, lock, events -----------------------------------------------


def write_result(root: Path, result: VerifyResult) -> Path:
    target = result_path(root, result.slug)
    statepath.guard_write(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle_fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(target.parent))
    try:
        with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
            json.dump(to_dict(result), handle, separators=(",", ":"), ensure_ascii=False)
        os.replace(tmp_name, target)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return target


def load_result(root: Path, slug: str) -> VerifyResult | None:
    """The stored result, or None when there is none (or it is unreadable)."""
    try:
        raw = json.loads(result_path(root, slug).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        return from_dict(raw)
    except ValueError:
        return None


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def is_running(root: Path, slug: str) -> bool:
    try:
        pid = int(_running_path(root, slug).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    return _pid_alive(pid)


def status(root: Path, slug: str, head: str | None = None) -> str:
    """``running`` | ``none`` | ``stale`` (another head) | ``verified`` | ``unverified`` | ``failed``.

    ``unverified`` is the result of a worker without a brief header: it was never checked, so it
    is neither verified nor a failure.
    """
    if is_running(root, slug):
        return "running"
    result = load_result(root, slug)
    if result is None:
        return "none"
    if head and result.head != head:
        return "stale"
    if result.limited:
        return "unverified"
    return "verified" if result.ok else "failed"


def _acquire(root: Path, slug: str, *, bg: bool) -> int:
    """Open and flock the slug's lock file; ``--bg`` raises AlreadyRunning instead of waiting."""
    path = _lock_path(root, slug)
    statepath.guard_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        handle = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as err:
        raise VerifyError(f"cannot open the verify lock {path}: {err.strerror}") from err
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | (fcntl.LOCK_NB if bg else 0))
    except BlockingIOError:
        os.close(handle)
        raise AlreadyRunning(slug) from None
    except OSError:
        os.close(handle)
        raise
    return handle


def _write_running(root: Path, slug: str) -> None:
    path = _running_path(root, slug)
    statepath.guard_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{os.getpid()}\n", encoding="utf-8")


def _clear_running(root: Path, slug: str) -> None:
    path = _running_path(root, slug)
    try:
        statepath.guard_write(path)
        path.unlink(missing_ok=True)
    except OSError:
        pass  # cleanup never masks the result


def announce(root: Path, result: VerifyResult) -> None:
    """One watcher event: ``progress`` for a skip or a pass, ``failed`` (wakes the lead) otherwise."""
    if result.limited and result.reasons == (NO_HEADER_REASON,):
        kind = events.Kind.PROGRESS.value
        summary = "verify: skipped (no brief header)"
    elif result.ok:
        if result.check is not None:
            detail = f"{result.ahead} commits, check {result.check.secs:g}s"
            if result.check.baseline:
                detail += ", KNOWN-FAILING (baseline)"
        else:
            detail = f"{result.ahead} commits, no check"
        kind = events.Kind.PROGRESS.value
        summary = f"verify: ok ({detail})"
    else:
        kind = events.Kind.FAILED.value
        summary = f"verify: {result.reasons[0] if result.reasons else 'failed'}"
    raw = events.from_state(
        root, result.slug, kind, clip(summary, events.LIMITS["summary"]), source=events.Source.WATCHER.value
    )
    try:
        events.submit(root, raw)
    except (events.EventError, OSError) as err:
        print(f"note: could not record the verify event ({err})", file=sys.stderr)


def run(root: Path, slug: str, timeout: float, *, bg: bool = False) -> VerifyResult:
    """Verify one worker under its lock; raises AlreadyRunning when ``--bg`` finds it busy.

    The queued rerun is read once more after the lock is released, because a ``--bg`` run that
    finds the lock busy writes its flag while the run before it is between the last check and
    the unlock.
    """
    state = _state(root, slug)
    worktree = _worktree(state, slug)
    result = _one_pass(root, slug, state, worktree, timeout, bg=bg)
    for _ in range(MAX_PASSES - 1):
        repeat = _rerun_wanted(root, slug, result, worktree)
        if not repeat and rerun_path(root, slug).exists():
            repeat = _rerun_wanted(root, slug, result, worktree)  # the lock is free: look again
        if not repeat:
            break
        try:
            result = _one_pass(root, slug, state, worktree, timeout, bg=True)
        except AlreadyRunning:
            break  # the run that took the lock verifies this head itself
    return result


def _one_pass(
    root: Path,
    slug: str,
    state: Mapping[str, object],
    worktree: str,
    timeout: float,
    *,
    bg: bool,
) -> VerifyResult:
    """One inspect, result and event under the lock; AlreadyRunning when ``bg`` finds it busy."""
    handle = _acquire(root, slug, bg=bg)
    try:
        _write_running(root, slug)
        try:
            result = inspect(root, slug, state, worktree, timeout)
            write_result(root, result)
            announce(root, result)
            return result
        finally:
            _clear_running(root, slug)
    finally:
        os.close(handle)


def rerun_path(root: Path, slug: str) -> Path:
    return _verify_dir(root) / f"{slug}{RERUN_SUFFIX}"


def queue_rerun(root: Path, slug: str) -> None:
    """Ask the run that holds the lock to check again: it reads this once the lock is free."""
    path = rerun_path(root, slug)
    statepath.guard_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{os.getpid()}\n", encoding="utf-8")


def needs_rerun(queued: bool, verified_head: str, current_head: str | None) -> bool:
    """A queued rerun is only worth a second pass when the head moved since the result."""
    return queued and bool(current_head) and current_head != verified_head


def _consume_rerun(root: Path, slug: str) -> bool:
    path = rerun_path(root, slug)
    if not path.exists():
        return False
    try:
        path.unlink()
    except OSError:
        pass  # a flag that will not go away must not fail the run
    return True


def _rerun_wanted(root: Path, slug: str, result: VerifyResult, worktree: str) -> bool:
    """Consume a queued rerun; True when it asks for another pass because the head moved."""
    queued = _consume_rerun(root, slug)
    return needs_rerun(queued, result.head, _git(worktree, "rev-parse", "HEAD"))


# --- CLI ----------------------------------------------------------------------


def default_timeout() -> float:
    raw = os.environ.get("LEAD_VERIFY_TIMEOUT", "")
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_TIMEOUT
    return value if value > 0 else DEFAULT_TIMEOUT


def _describe(result: VerifyResult) -> str:
    if result.check is not None:
        detail = f"{result.ahead} ahead of {result.base[:7]}, check {result.check.secs:g}s"
        if result.check.baseline:
            detail += ", KNOWN-FAILING (baseline)"
        return detail
    return f"{result.ahead} ahead of {result.base[:7]}, no check"


def _slug_ok(slug: str) -> bool:
    return bool(events.SLUG_RE.match(slug)) and len(slug) <= events.LIMITS["slug"]


def failed_result(root: Path, slug: str, reason: str) -> VerifyResult:
    """A not-ok result for a run that could not inspect: the error line becomes the reason."""
    state = events.load_state(root, slug)
    header = header_of(state) if state else None
    kind = header.kind if header is not None else brief.Kind.CODE
    head = base = ""
    raw = state.get("worktreePath")
    worktree = raw if isinstance(raw, str) and raw else ""
    if worktree and Path(worktree).is_dir():
        head = _git(worktree, "rev-parse", "HEAD") or ""
        try:
            base = resolve_base(state, worktree, slug)
        except VerifyError:
            base = ""
    return VerifyResult(
        v=VERSION,
        slug=slug,
        ok=False,
        at=round(time.time(), 3),
        head=head,
        base=base,
        ahead=0,
        dirty=0,
        kind=kind.value,
        limited=header is None,
        outside=(),
        check=None,
        reasons=(clip(reason, REASON_MAX),),
    )


def report_failure(root: Path, slug: str, reason: str) -> int:
    """A detached run cannot print into a terminal: leave the failure as a result and an event."""
    result = failed_result(root, slug, reason)
    try:
        write_result(root, result)
    except OSError as err:
        print(f"error: {reason}; cannot write {result_path(root, slug)}: {err.strerror}", file=sys.stderr)
        return 2
    announce(root, result)
    print(f"verify failed: {slug}: {result.reasons[0]}")
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="verify.py", description="verify a worker's worktree before trusting done")
    parser.add_argument("slug")
    parser.add_argument("--timeout", type=float, help="seconds for the brief's check (default LEAD_VERIFY_TIMEOUT or 900)")
    parser.add_argument("--bg", action="store_true", help="do not wait for another run of this slug")
    args = parser.parse_args(argv)
    timeout = default_timeout() if args.timeout is None else args.timeout
    if timeout <= 0:
        print("error: --timeout must be a positive number of seconds", file=sys.stderr)
        return 2
    root = events.state_dir()
    try:
        result = run(root, args.slug, timeout, bg=args.bg)
    except AlreadyRunning:
        try:
            queue_rerun(root, args.slug)
        except OSError:
            print(f"verify already running for {args.slug}")
            return 0
        print(f"verify already running for {args.slug}; rerun queued")
        return 0
    except (VerifyError, OSError) as err:
        if args.bg and _slug_ok(args.slug):
            return report_failure(root, args.slug, str(err))
        print(f"error: {err}", file=sys.stderr)
        return 2
    if result.limited:
        print(f"unverified: {result.slug} (no brief header)")
        return 0
    if result.ok:
        print(f"verified: {result.slug} ({_describe(result)})")
        return 0
    print(f"verify failed: {result.slug}: {result.reasons[0] if result.reasons else 'unknown'}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
