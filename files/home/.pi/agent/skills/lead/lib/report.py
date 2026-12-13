#!/usr/bin/env python3
"""Worker → lead report (``report.sh``): one validated inbox event, ledger kept true.

Slug, lead, group and git counts are detected from the current worktree. Success
prints exactly one line; every error is one line that names the fix.
"""
from __future__ import annotations

import dataclasses
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import events  # noqa: E402
import statepath  # noqa: E402
import verify  # noqa: E402

HELP = """usage: report.sh KIND "one line" [--slug S]   (run exactly one of done/need/failed last)
  done "what you finished"                          lead is told; you are finished
  need "question?" --rec "your answer" [--opt A --opt B] [--only-you]
                                                    then end your turn and wait
  failed "what broke and what you tried"
  progress "short note"                             optional; never wakes the lead"""

KINDS = ("done", "need", "failed", "progress")
LEDGER_PY = Path(__file__).resolve().parent / "ledger.py"
VERIFY_SH = Path(__file__).resolve().parent.parent / "scripts" / "verify.sh"
RERUN_PASSES = 2  # a queued rerun makes verify.sh run the check once more
WRAPPER_GRACE = 60


class UsageError(Exception):
    pass


class HelpRequested(Exception):
    pass


@dataclasses.dataclass
class Args:
    kind: str
    text: str | None = None
    slug: str | None = None
    rec: str | None = None
    sha: str | None = None
    options: list[str] = dataclasses.field(default_factory=list)
    only_you: bool = False


def parse(argv: Sequence[str]) -> Args:
    args = list(argv)
    if not args or args[0] in ("-h", "--help", "help"):
        raise HelpRequested
    kind = args.pop(0)
    if kind not in KINDS:
        raise UsageError(f"unknown kind '{kind}'; use one of: {', '.join(KINDS)}")
    out = Args(kind=kind)
    literal = False  # after "--" everything is text, even "-5% latency"
    while args:
        arg = args.pop(0)
        if not literal and arg == "--":
            literal = True
        elif not literal and arg in ("--rec", "--opt", "--slug", "--sha"):
            if not args:
                raise UsageError(f"{arg} needs a value")
            value = args.pop(0)
            if arg == "--opt":
                out.options.append(value)
            else:
                setattr(out, arg[2:], value)
        elif not literal and arg == "--only-you":
            out.only_you = True
        elif not literal and arg in ("-h", "--help"):
            raise HelpRequested
        elif not literal and arg.startswith("-") and arg != "-":
            raise UsageError(f"unknown option {arg}; see report.sh --help (put text starting with - after --)")
        elif out.text is None:
            out.text = arg
        else:
            raise UsageError('too many arguments; quote the text: report.sh done "one line"')
    if out.text is None or not out.text.strip():
        what = "question" if kind == "need" else "summary"
        raise UsageError(f'missing {what}; usage: report.sh {kind} "one line"')
    if kind != "need" and (out.rec is not None or out.options or out.only_you):
        raise UsageError("--rec, --opt and --only-you are only for need")
    if kind == "need" and not (out.rec and out.rec.strip()):
        raise UsageError('need requires --rec "your recommended answer"')
    return out


def find_slug(root: Path, cwd: Path) -> str:
    top = cwd
    try:
        out = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=10)
        if out.returncode == 0 and out.stdout.strip():
            top = Path(out.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    here = {top.resolve(), cwd.resolve()}
    best: tuple[int, str] | None = None
    try:
        files = sorted(root.glob("*.json"))
    except OSError:
        files = []
    for path in files:
        if path.name.startswith("."):
            continue
        state = events.load_state(root, path.stem)
        slug, wt = state.get("slug"), state.get("worktreePath")
        if not isinstance(slug, str) or not isinstance(wt, str) or not events.SLUG_RE.match(slug):
            continue
        wt_path = Path(wt).resolve()
        if any(p == wt_path or wt_path in p.parents for p in here):
            if best is None or len(str(wt_path)) > best[0]:
                best = (len(str(wt_path)), slug)
    if best is None:
        raise UsageError("this directory is not a lead worker worktree; pass --slug S")
    return best[1]


def write_marker(root: Path, slug: str, raw: dict[str, object]) -> None:
    """Authoritative done marker (silences the watcher's exited/stall for this worker)."""
    statepath.guard_write(root)
    directory = root / "done"
    if directory.is_symlink():
        raise OSError(f"refuse: symlinked marker directory {directory}")
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{slug}.json"
    if target.is_symlink():
        raise OSError(f"refuse: symlinked marker file {target}")
    body = {"slug": slug, "sha": raw.get("sha") or "", "ahead": raw.get("ahead") or 0,
            "dirty": raw.get("dirty") or 0, "note": raw.get("summary"),
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    fd, tmp = tempfile.mkstemp(prefix=f".{slug}.", dir=directory)
    with os.fdopen(fd, "w") as handle:
        json.dump(body, handle)
    os.replace(tmp, target)


def full_sha(worktree: str | None, sha: str) -> str:
    """``--sha`` as the full commit id: the done marker is compared to verify's full ``head``."""
    where = worktree or str(Path.cwd())
    rev = f"{sha}^{{commit}}"
    try:
        out = subprocess.run(["git", "-C", where, "rev-parse", "--verify", rev],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as err:
        raise UsageError(f"cannot run git in {where} to resolve sha '{sha}': {err}") from None
    resolved = out.stdout.strip()
    if out.returncode != 0 or not events.SHA_RE.fullmatch(resolved):
        raise UsageError(f"unknown sha '{sha}' in {where}; pass a commit of the worker's worktree "
                         f"(git -C {where} rev-parse --verify {rev})")
    return resolved


def ledger_project(state: dict[str, object]) -> str | None:
    project = state.get("ledgerProject")
    if isinstance(project, str) and project:
        return project
    repo = state.get("repoRoot")
    return Path(repo).name if isinstance(repo, str) and repo else None


def ledger(state: dict[str, object], *args: str) -> None:
    """Best effort; silently skipped when the project has no ledger."""
    project = ledger_project(state)
    if not project:
        return
    ledger_dir = Path(os.environ.get("LEDGER_DIR") or Path.home() / ".pi/agent/state/ledger").expanduser()
    if not (ledger_dir / f"{project}.json").is_file():
        return
    try:
        subprocess.run([sys.executable, str(LEDGER_PY), "--project", project, *args],
                       capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def wrapper_timeout() -> int:
    """Seconds for the detached wrapper: every pass of the check plus room to start and report."""
    return math.ceil(RERUN_PASSES * verify.default_timeout() + WRAPPER_GRACE)


def start_verify(root: Path, slug: str, worktree: str | None) -> bool:
    """Start ``verify.sh --bg`` detached; the worker never waits and a failure here is ignored.

    The old result goes first: it describes an older head and would read as this run's answer.
    """
    if os.environ.get("LEAD_VERIFY_AUTO") == "0":
        return False
    result = root / "verify" / f"{slug}.json"
    log = root / "verify" / f"{slug}.out"
    try:
        statepath.guard_write(result)
        result.parent.mkdir(parents=True, exist_ok=True)
        result.unlink(missing_ok=True)
        with open(log, "ab") as handle:
            subprocess.Popen(
                ["timeout", str(wrapper_timeout()), str(VERIFY_SH), slug, "--bg"],
                cwd=worktree or str(Path.cwd()),
                stdin=subprocess.DEVNULL,
                stdout=handle,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError:
        return False
    return True


def run(argv: Sequence[str]) -> str:
    opts = parse(argv)
    root = events.state_dir()
    kind = opts.kind
    slug = opts.slug or find_slug(root, Path.cwd())
    if not events.SLUG_RE.match(slug):
        raise UsageError(f"invalid slug '{slug}' (kebab-case)")
    state = events.load_state(root, slug)
    if not state:
        raise UsageError(f"no worker state for '{slug}'; check the slug (status.sh --all)")
    text = " ".join((opts.text or "").split())
    if opts.sha:
        worktree = state.get("worktreePath")
        opts.sha = full_sha(worktree if isinstance(worktree, str) else None, opts.sha)
    need: dict[str, object] = {}
    if kind == "need":
        summary = clip(text, events.LIMITS["summary"])
        need = {"question": text, "rec": " ".join((opts.rec or "").split()),
                "options": [" ".join(o.split()) for o in opts.options],
                "only_you": opts.only_you}
    else:
        summary = text
    raw = events.from_state(root, slug, kind, summary, source=events.Source.WORKER.value,
                            sha=opts.sha or None, **need)
    try:
        event = events.validate(raw)
    except events.EventError as err:
        events.reject(root, raw, str(err))
        raise UsageError(str(err)) from None
    events.append(root, event)
    verifying = False
    if kind == "done":
        write_marker(root, slug, raw)
        worktree = state.get("worktreePath")
        verifying = start_verify(root, slug, worktree if isinstance(worktree, str) else None)

    if kind in ("done", "failed"):
        ledger(state, "resolve-ref", slug, "--kind", "running")
    elif kind == "need":
        item_kind = "only-you" if event.only_you else "need"
        ledger(state, "add", item_kind, clip(f"{slug}: {event.question}", 300),
               "--rec", event.rec or "", "--ref", slug)
    if not event.lead:
        line = f"ok: recorded ({kind}); no lead terminal is registered for {slug}"
    else:
        line = f"ok: lead notified ({kind})"
    return line + (" — verify started" if verifying else "")


def main(argv: Sequence[str] | None = None) -> int:
    try:
        print(run(sys.argv[1:] if argv is None else argv))
    except HelpRequested:
        print(HELP)
    except UsageError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
