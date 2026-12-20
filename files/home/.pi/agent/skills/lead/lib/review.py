#!/usr/bin/env python3
"""Build one review package for a worker's diff: ``review-pack.sh SLUG [--since SHA]``.

A reviewer reads one file instead of a worktree: the pinned brief, the base sha and the
range, the commits, the diff stat, the diff (generated files listed but not shown, the
text capped at ``LEAD_REVIEW_MAX_BYTES``), the verify result and the output format.

Packs land in ``LEAD_REVIEWS_DIR`` (default ``~/.pi/agent/state/reviews``) as
``<slug>/pack-<n>.md``, ``n`` one above the highest existing pack, so a second review of
the same slice never overwrites the first. A fix round is reviewed on its own diff only:
unless ``--since`` is given, the range starts at the head the last fix round recorded
(``fix.history[-1].fromHead``).

CLI: ``review.py SLUG [--since SHA]``. Prints the absolute pack path; every error is one
line naming the fix and exits 2.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Final

sys.path.insert(0, str(Path(__file__).resolve().parent))
import events  # noqa: E402
import statepath  # noqa: E402
import verify  # noqa: E402
import brief  # noqa: E402

PACK_PREFIX: Final = "pack-"
PACK_SUFFIX: Final = ".md"
DEFAULT_MAX_BYTES: Final = 150_000
GIT_TIMEOUT: Final = 120
CHECK_TIMEOUT: Final = 600
CHECK_TAIL_LINES: Final = 120
CHECK_HEADER: Final = "Check results (run by lead, not by reviewer)"
SHORT_SHA: Final = 7
NO_BRIEF: Final = "(no pinned brief)"
OUTPUT_FORMAT: Final = "P0|P1|P2 | file:line | finding | fix"

# Generated files are listed, never shown: nobody reviews a lockfile or a bundle.
GENERATED_BASENAMES: Final = frozenset(
    {
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "Cargo.lock",
        "poetry.lock",
        "uv.lock",
        "Gemfile.lock",
        "composer.lock",
        "go.sum",
    }
)
GENERATED_SUFFIXES: Final = (".min.js", ".min.css", ".map", ".snap")
GENERATED_SEGMENTS: Final = frozenset({"dist", "build", "__pycache__", "node_modules"})


class ReviewError(ValueError):
    """One-line reason that names the fix."""


@dataclasses.dataclass(frozen=True)
class BriefCheck:
    """The brief's check command run by the lead in the worker worktree."""

    cmd: str
    rc: int | None
    timed_out: bool
    output: str
    baseline: bool = False
    note: str | None = None


@dataclasses.dataclass(frozen=True)
class Entry:
    """One changed path (a rename carries both names) and whether its diff is shown."""

    label: str
    paths: tuple[str, ...]
    generated: bool


@dataclasses.dataclass(frozen=True)
class DiffParts:
    """The diff text and the labels the pack lists instead of showing that file's diff."""

    text: str
    generated: list[str]
    truncated: list[str]
    skipped: list[str]


# --- state, paths -------------------------------------------------------------


def reviews_root() -> Path:
    """``LEAD_REVIEWS_DIR`` (absolute) or the real ``~/.pi/agent/state/reviews``."""
    raw = os.environ.get("LEAD_REVIEWS_DIR")
    return Path(raw).expanduser().resolve() if raw else Path.home() / ".pi/agent/state/reviews"


def slug_dir(root: Path, slug: str) -> Path:
    return Path(root) / slug


def next_pack_number(directory: Path) -> int:
    """One above the highest existing ``pack-<n>.md`` in ``directory`` (1 when empty)."""
    highest = 0
    for path in Path(directory).glob(f"{PACK_PREFIX}*{PACK_SUFFIX}"):
        digits = path.name[len(PACK_PREFIX) : -len(PACK_SUFFIX)]
        if digits.isdigit():
            highest = max(highest, int(digits))
    return highest + 1


def worker_state(root: Path, slug: str) -> dict[str, object]:
    if not events.SLUG_RE.match(slug) or len(slug) > events.LIMITS["slug"]:
        raise ReviewError(f"invalid slug '{slug}'; kebab-case, max {events.LIMITS['slug']} chars")
    state = events.load_state(root, slug)
    if not state:
        raise ReviewError(f"no worker state for '{slug}'; check the slug (status.sh --all)")
    return state


def worktree_of(state: Mapping[str, object], slug: str) -> str:
    raw = state.get("worktreePath")
    worktree = raw if isinstance(raw, str) and raw else ""
    if not worktree or not Path(worktree).is_dir():
        raise ReviewError(
            f"worktree of '{slug}' is missing ({worktree or 'no worktreePath in the state'});"
            f" close.sh {slug} removes the stale registration"
        )
    return worktree


def max_bytes_from_env() -> int:
    raw = os.environ.get("LEAD_REVIEW_MAX_BYTES", "")
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_MAX_BYTES
    return value if value > 0 else DEFAULT_MAX_BYTES


# --- git ----------------------------------------------------------------------


def _run_git(worktree: str, *args: str) -> subprocess.CompletedProcess[bytes]:
    """Run git read-only in the worktree; ``GIT_OPTIONAL_LOCKS=0`` keeps reviews from writing.

    Bytes, not text: a diff or a path with non-UTF-8 bytes must not turn into a traceback.
    """
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
    try:
        return subprocess.run(["git", "-C", worktree, *args], capture_output=True, timeout=GIT_TIMEOUT, env=env)
    except (OSError, subprocess.SubprocessError) as err:
        raise ReviewError(f"cannot run git {' '.join(args)} in {worktree}: {err}") from err


def _decode(raw: bytes) -> str:
    """UTF-8 with replacement characters, so one bad byte never loses the whole diff."""
    return raw.decode("utf-8", "replace")


def git(worktree: str, *args: str) -> str:
    done = _run_git(worktree, *args)
    if done.returncode != 0:
        lines = _decode(done.stderr).strip().splitlines()
        raise ReviewError(
            f"cannot run git {' '.join(args)} in {worktree}: {lines[0] if lines else 'git failed'}"
        )
    return _decode(done.stdout)


def git_or_none(worktree: str, *args: str) -> str | None:
    """Stripped stdout, or None when git failed (for probes such as ``rev-parse --verify``)."""
    done = _run_git(worktree, *args)
    return _decode(done.stdout).strip() if done.returncode == 0 else None


def resolve_base(state: Mapping[str, object], worktree: str, slug: str) -> str:
    """The pinned ``baseSha``, else the merge base of the state's base branch and HEAD."""
    try:
        return verify.resolve_base(state, worktree, slug)
    except verify.VerifyError as err:
        raise ReviewError(str(err)) from err


def last_fix_round(state: Mapping[str, object]) -> tuple[str, int] | None:
    """``(fromHead, round)`` of the newest fix round, or None when the state has no fix history."""
    fix = state.get("fix")
    if not isinstance(fix, Mapping):
        return None
    history = fix.get("history")
    if not isinstance(history, list) or not history:
        return None
    newest = history[-1]
    if not isinstance(newest, Mapping):
        return None
    sha = newest.get("fromHead")
    if not isinstance(sha, str) or not events.SHA_RE.match(sha):
        return None
    number = newest.get("round")
    if isinstance(number, int) and not isinstance(number, bool) and number > 0:
        return sha, number
    return sha, len(history)


def resolve_since(
    worktree: str, base: str, state: Mapping[str, object], requested: str | None
) -> tuple[str, int | None]:
    """The diff range start and, when it comes from a fix round, that round's number."""
    if requested:
        resolved = git_or_none(worktree, "rev-parse", "--verify", "--quiet", f"{requested}^{{commit}}")
        if not resolved:
            raise ReviewError(
                f"bad --since '{requested}': not a commit in {worktree}; pass a sha from git log --oneline"
            )
        return resolved, None
    fix = last_fix_round(state)
    if fix is None:
        return base, None
    sha, number = fix
    resolved = git_or_none(worktree, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}")
    if not resolved:
        raise ReviewError(
            f"fix round {number} head {sha[:SHORT_SHA]} is gone from {worktree} (rewritten history?);"
            f" pass --since {base[:SHORT_SHA]} to review the whole diff"
        )
    return resolved, number


def is_generated(path: str) -> bool:
    parts = path.split("/")
    if parts[-1] in GENERATED_BASENAMES:
        return True
    if parts[-1].endswith(GENERATED_SUFFIXES):
        return True
    return any(part in GENERATED_SEGMENTS for part in parts)


def changed_entries(worktree: str, since: str, head: str) -> list[Entry]:
    """Every changed path in ``since..head``; a rename is one entry carrying both names."""
    raw = git(worktree, "diff", "-M", "--name-status", "-z", f"{since}..{head}")
    fields = raw.split("\0")
    entries: list[Entry] = []
    index = 0
    while index < len(fields):
        status = fields[index]
        if not status:
            index += 1
            continue
        if status[0] in ("R", "C") and index + 2 < len(fields):
            old, new = fields[index + 1], fields[index + 2]
            paths: tuple[str, ...] = (old, new)
            label = f"{old} -> {new}"
            index += 3
        elif index + 1 < len(fields):
            paths = (fields[index + 1],)
            label = paths[0]
            index += 2
        else:
            break
        entries.append(Entry(label=label, paths=paths, generated=any(is_generated(p) for p in paths)))
    return entries


def entry_diff(worktree: str, since: str, head: str, entry: Entry) -> str:
    return git(worktree, "diff", "-M", "-U10", f"{since}..{head}", "--", *entry.paths)


def head_within_cap(text: str, max_bytes: int) -> str:
    """The longest whole-line head of ``text`` within ``max_bytes``.

    A file whose first line alone exceeds the cap has no line boundary in range, so it is
    cut on a byte edge; an empty head would read as "this file changed nothing".
    """
    used = 0
    kept: list[str] = []
    for line in text.splitlines(keepends=True):
        size = len(line.encode("utf-8"))
        if used + size > max_bytes:
            break
        kept.append(line)
        used += size
    if kept:
        return "".join(kept)
    return _decode(text.encode("utf-8")[:max_bytes]) if max_bytes > 0 else ""


def build_diff(
    worktree: str, since: str, head: str, entries: Sequence[Entry], max_bytes: int
) -> DiffParts:
    """Every file that fits under the cap is shown; the cap never hides every later file.

    A file that does not fit is listed and the next one is tried. When not a single file
    fits, the first over-cap file is shown cut at a line boundary and named as truncated.
    """
    generated = [entry.label for entry in entries if entry.generated]
    kept = [entry for entry in entries if not entry.generated]
    shown: list[str] = []
    total = 0
    overflow: list[tuple[Entry, str]] = []
    for entry in kept:
        text = entry_diff(worktree, since, head, entry)
        size = len(text.encode("utf-8"))
        if total + size <= max_bytes:
            shown.append(text)
            total += size
        else:
            overflow.append((entry, text))
    if shown or not overflow:
        return DiffParts("".join(shown), generated, [], [entry.label for entry, _ in overflow])
    entry, text = overflow[0]
    return DiffParts(
        head_within_cap(text, max_bytes),
        generated,
        [entry.label],
        [other.label for other, _ in overflow[1:]],
    )


def brief_check_cmd(state: Mapping[str, object]) -> str:
    """The brief's check command from the pinned header, else the pinned brief file."""
    header = verify.header_of(state)
    cmd = header.check if header is not None else ""
    if not cmd:
        raw = state.get("brief")
        if isinstance(raw, str) and raw:
            try:
                parsed, _ = brief.parse(Path(raw).read_text(encoding="utf-8", errors="replace"))
            except (OSError, brief.BriefError):
                parsed = None
            if parsed is not None:
                cmd = parsed.check
    return cmd


def cached_check(root: Path, slug: str, head: str, cmd: str) -> BriefCheck | None:
    """A verify log/result for the same head, reused instead of re-running the check."""
    result = verify.load_result(root, slug)
    if result is None or result.head != head or result.check is None:
        return None
    if result.check.cmd != cmd:
        return None
    try:
        output = verify.log_path(root, slug).read_text(encoding="utf-8", errors="replace")
    except OSError:
        output = ""
    check = result.check
    return BriefCheck(
        cmd=check.cmd,
        rc=check.rc,
        timed_out=check.timed_out,
        output=output,
        baseline=check.baseline,
    )


def run_brief_check(root: Path, slug: str, state: Mapping[str, object], worktree: str, head: str) -> BriefCheck | None:
    """Reuse verify's result/log for this head, else run the brief's check under verify's slug lock."""
    cmd = brief_check_cmd(state)
    if not cmd:
        return None
    cached = cached_check(root, slug, head, cmd)
    if cached is not None:
        return cached
    try:
        lock = verify._acquire(root, slug, bg=True)
    except verify.AlreadyRunning:
        return BriefCheck(cmd=cmd, rc=None, timed_out=False, output="", note="verify running")
    except verify.VerifyError as err:
        raise ReviewError(str(err)) from err
    try:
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
            raise ReviewError(f"cannot run the brief's check '{cmd}': {err}") from err
        timed_out = False
        try:
            output, _ = proc.communicate(timeout=CHECK_TIMEOUT)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            try:
                output, _ = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired as stuck:
                output = stuck.output or b""
                for stream in (proc.stdout, proc.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except OSError:
                            pass
                try:
                    proc.wait(timeout=5)
                except subprocess.SubprocessError:
                    pass
        rc = None if timed_out else proc.returncode
        return BriefCheck(cmd=cmd, rc=rc, timed_out=timed_out, output=_decode(output))
    finally:
        os.close(lock)


def check_section(result: BriefCheck | None) -> str:
    """The Check results section: the command, its exit status and the output tail."""
    header = f"\n## {CHECK_HEADER}\n\n"
    if result is None:
        return header + "no check command found in brief\n"
    if result.note is not None:
        return f"{header}Command: `{result.cmd}`\nStatus: {result.note}\n"
    status = f"timed out after {CHECK_TIMEOUT} s" if result.timed_out else f"exit code {result.rc}"
    if result.baseline:
        status += " (KNOWN-FAILING (baseline))"
    tail = "\n".join(result.output.splitlines()[-CHECK_TAIL_LINES:])
    return f"{header}Command: `{result.cmd}`\nStatus: {status}\n\n{fenced(tail)}"


# --- the package --------------------------------------------------------------


def _fence_run(line: str) -> int:
    stripped = line.lstrip()
    return len(stripped) - len(stripped.lstrip("`")) if stripped.startswith("```") else 0


def fenced(text: str, info: str = "") -> str:
    """A backtick block whose fence is longer than any run inside it (briefs embed fences)."""
    body = text if not text or text.endswith("\n") else text + "\n"
    longest = max((_fence_run(line) for line in body.splitlines()), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{info}\n{body}{fence}\n"


def brief_of(state: Mapping[str, object]) -> str:
    """The Brief section body: the pinned text in a fence, or one line saying why not."""
    raw = state.get("brief")
    if not isinstance(raw, str) or not raw:
        return f"{NO_BRIEF}\n"
    try:
        return fenced(Path(raw).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return f"(pinned brief unreadable: {raw})\n"


def verify_verdict(result: verify.VerifyResult | None, head: str) -> str:
    """``verified`` | ``FAILED: …`` | ``not verified`` | ``stale: result is for <short head>``."""
    if result is None:
        return "not verified"
    if result.head != head:
        return f"stale: result is for {result.head[:SHORT_SHA]}"
    if result.ok:
        return "verified"
    return f"FAILED: {result.reasons[0] if result.reasons else 'no reason recorded'}"


def build_pack(
    *,
    slug: str,
    number: int,
    state: Mapping[str, object],
    worktree: str,
    base: str,
    since: str,
    fix_round: int | None,
    head: str,
    root: Path,
    max_bytes: int,
    check: BriefCheck | None,
) -> str:
    """The whole markdown pack, sections in the order the reviewer prompts expect."""
    note = f" (fix round {fix_round} diff only)" if fix_round is not None else ""
    parts: list[str] = [
        f"# Review package: {slug} (pack {number})\n\n",
        f"Worktree: {worktree} (read-only for reviewers). Base: {base}. Range: {since}..{head}{note}\n",
    ]
    parts.append(f"\n## Brief\n\n{brief_of(state)}")
    parts.append(f"\n## Commits\n\n{fenced(git(worktree, 'log', '--oneline', f'{since}..{head}'))}")
    parts.append(f"\n## Diff stat\n\n{fenced(git(worktree, 'diff', '--stat', f'{since}..{head}'))}")
    diff = build_diff(worktree, since, head, changed_entries(worktree, since, head), max_bytes)
    diff_section = f"\n## Diff\n\n{fenced(diff.text)}"
    if diff.generated:
        diff_section += f"\nSkipped (generated): {', '.join(diff.generated)}\n"
    if diff.truncated:
        diff_section += f"\nTruncated (size cap): {', '.join(diff.truncated)}\n"
    if diff.skipped:
        diff_section += f"\nSkipped (size cap): {', '.join(diff.skipped)}\n"
    parts.append(diff_section)
    result = verify.load_result(root, slug)
    verify_section = f"\n## Verify\n\n{verify_verdict(result, head)}\n"
    if result is not None:
        verify_section += f"\n{fenced(json.dumps(verify.to_dict(result), indent=2, ensure_ascii=False), 'json')}"
    parts.append(verify_section)
    parts.append(check_section(check))
    parts.append(f"\n## Reviewer output format\n\n{OUTPUT_FORMAT} — or `none`.\n")
    return "".join(parts)


def write_pack(directory: Path, start: int, render: Callable[[int], str]) -> Path:
    """Create the first free ``pack-<n>.md`` from ``start`` up; an existing pack is never replaced.

    ``os.link`` from a temp file in the same directory fails when the name is taken, so two
    reviewers starting at once get ``pack-2`` and ``pack-3`` instead of one overwriting the
    other. ``render`` is called per attempt because a pack's title carries its number.
    """
    statepath.guard_write(Path(directory) / f"{PACK_PREFIX}{start}{PACK_SUFFIX}")
    Path(directory).mkdir(parents=True, exist_ok=True)
    number = start
    while True:
        target = Path(directory) / f"{PACK_PREFIX}{number}{PACK_SUFFIX}"
        handle_fd, tmp_name = tempfile.mkstemp(prefix=f".{PACK_PREFIX}", dir=str(directory))
        tmp = Path(tmp_name)
        try:
            with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
                handle.write(render(number))
            os.link(tmp, target)
        except FileExistsError:
            number += 1
            continue
        finally:
            tmp.unlink(missing_ok=True)
        return target


def build(root: Path, reviews: Path, slug: str, since_arg: str | None) -> Path:
    """Write one pack and return its path; raises ReviewError for every input problem."""
    state = worker_state(root, slug)
    worktree = worktree_of(state, slug)
    base = resolve_base(state, worktree, slug)
    head = git(worktree, "rev-parse", "HEAD").strip()
    if not head:
        raise ReviewError(f"cannot read HEAD in {worktree}; check the worktree")
    since, fix_round = resolve_since(worktree, base, state, since_arg)
    check = run_brief_check(root, slug, state, worktree, head)

    def pack_text(number: int) -> str:
        return build_pack(
            slug=slug,
            number=number,
            state=state,
            worktree=worktree,
            base=base,
            since=since,
            fix_round=fix_round,
            head=head,
            root=root,
            max_bytes=max_bytes_from_env(),
            check=check,
        )

    directory = slug_dir(reviews, slug)
    return write_pack(directory, next_pack_number(directory), pack_text)


# --- CLI ----------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="review.py", description="build one review package for a worker's diff")
    parser.add_argument("slug")
    parser.add_argument(
        "--since",
        metavar="SHA",
        help="review only the commits after this sha (default: the last fix round's head, else the base)",
    )
    args = parser.parse_args(argv)
    try:
        path = build(events.state_dir(), reviews_root(), args.slug, args.since)
    except (ReviewError, OSError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
