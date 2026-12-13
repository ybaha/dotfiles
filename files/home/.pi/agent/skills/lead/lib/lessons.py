#!/usr/bin/env python3
"""Per-project lessons (``lessons.sh``): at most one verified line per slice.

One file per project, ``${LEAD_LESSONS_DIR:-~/.pi/agent/state/lessons}/<project>.md``::

    # Lessons: dotfiles

    - 2025-01-31 s10-lessons: a lesson seen twice becomes a check, not another line

The project name is the ledger's and the plan's: the main worktree's directory name, so
a worker's worktree writes into the same file as its lead. The lead reads the file when
planning. ``add`` refuses a second line for the same slug (one line per slice) and only
notes a repeated text, so the file points at a check or a script instead of growing.

``add`` holds a ``flock`` on ``<file>.lock`` and saves atomically (tempfile +
``os.replace``), so two leads never interleave a line. Every write goes through the
state guard: a test run (``PI_LEAD_TEST=1``) cannot touch the real state dir.

CLI: ``lessons.py [--project P] add SLUG [--] TEXT | show``. The text may start with ``-``:
``add s1 "-x is wrong"`` and ``add s1 -- "-x is wrong"`` are both the one text argument.
"""
from __future__ import annotations

import argparse
import datetime
import fcntl
import os
import re
import sys
import tempfile
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Final

sys.path.insert(0, str(Path(__file__).resolve().parent))
import events  # noqa: E402
import plan  # noqa: E402
import statepath  # noqa: E402

SLUG_MAX: Final = events.LIMITS["slug"]
TEXT_MAX: Final = 200
CONTROL_RE: Final = re.compile(r"[\x00-\x1f\x7f]")
BULLET_RE: Final = re.compile(r"^- (?P<date>\d{4}-\d{2}-\d{2}) (?P<slug>[a-z0-9-]+): (?P<text>.+)$")
REPEAT_NOTE: Final = (
    "note: this lesson repeats an earlier one; turn it into a check or a script instead of more text"
)
DESCRIPTION: Final = "one verified lesson line per slice, per project"
USAGE_LINE: Final = 'lessons.sh [--project P] add SLUG [--] "one line" | show'


class LessonError(ValueError):
    """One-line reason that names the fix; the CLI prints it and exits 2."""


@dataclass(frozen=True)
class Lesson:
    date: str
    slug: str
    text: str

    def line(self) -> str:
        """The bullet as it appears in the file."""
        return f"- {self.date} {self.slug}: {self.text}"


# --- locations ----------------------------------------------------------------


def lessons_dir() -> Path:
    """``$LEAD_LESSONS_DIR`` or the real state dir's ``lessons/``."""
    raw = os.environ.get("LEAD_LESSONS_DIR")
    return Path(raw).expanduser() if raw else Path.home() / ".pi/agent/state/lessons"


def lessons_path(project: str) -> Path:
    return lessons_dir() / f"{project}.md"


def resolve_project(raw: str | None) -> str:
    """``--project P`` sanitised like the plans, else the cwd's main repository name."""
    if not raw:
        return plan.project_name()
    try:
        return plan.project_dir(raw)
    except plan.UsageError as err:
        raise LessonError(str(err)) from None


# --- the document -------------------------------------------------------------


def parse_lessons(text: str) -> list[Lesson]:
    """Well-formed bullets only; a hand-edited header or stray line is not a lesson."""
    lessons: list[Lesson] = []
    for raw in text.splitlines():
        found = BULLET_RE.match(raw)
        if found:
            lessons.append(Lesson(date=found["date"], slug=found["slug"], text=found["text"]))
    return lessons


def normalized(text: str) -> str:
    """Case- and whitespace-insensitive form, for spotting a repeated lesson."""
    return re.sub(r"\s+", " ", text).strip().casefold()


def check_slug(slug: str) -> str:
    if not events.SLUG_RE.fullmatch(slug) or len(slug) > SLUG_MAX:
        raise LessonError(f"invalid slug '{slug}'; kebab-case a-z0-9, max {SLUG_MAX} chars")
    return slug


def check_text(text: str) -> str:
    if CONTROL_RE.search(text):
        raise LessonError("text must be one line; remove the newline or control character")
    cleaned = text.strip()
    if not cleaned:
        raise LessonError("text is empty; pass one line of what the slice taught")
    if len(cleaned) > TEXT_MAX:
        raise LessonError(f"text is {len(cleaned)} chars, max {TEXT_MAX}; shorten it")
    return cleaned


def append_text(existing: str, project: str, lesson: Lesson) -> str:
    """The new file content: header first, then every earlier line, then the new bullet."""
    if not existing.strip():
        return f"# Lessons: {project}\n\n{lesson.line()}\n"
    body = existing.rstrip("\n")
    return f"{body}\n{lesson.line()}\n"


# --- files and locking --------------------------------------------------------


def read_text(path: Path) -> str:
    """The file's text, or ``""`` when it does not exist yet."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def save(path: Path, text: str) -> None:
    """Atomic save: tempfile in the same directory, fsync, ``os.replace``."""
    statepath.guard_write(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle_fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


@contextmanager
def locked(path: Path) -> Iterator[None]:
    """Exclusive flock on ``<file>.lock``; the one-per-slug check runs inside it."""
    lock_file = path.with_name(f"{path.name}.lock")
    statepath.guard_write(lock_file)
    lock_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with lock_file.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


# --- the commands -------------------------------------------------------------


def cmd_add(project: str, args: argparse.Namespace) -> int:
    slug = check_slug(args.slug)
    # ``text`` is a REMAINDER, so a dash-leading lesson arrives here as words, not as an option.
    text = check_text(" ".join(args.text))
    lesson = Lesson(date=datetime.date.today().isoformat(), slug=slug, text=text)
    path = lessons_path(project)
    repeated = False
    with locked(path):
        existing = read_text(path)
        earlier = parse_lessons(existing)
        if any(item.slug == slug for item in earlier):
            raise LessonError(f"{slug} already has a lesson; one line per slice")
        repeated = any(normalized(item.text) == normalized(text) for item in earlier)
        save(path, append_text(existing, project, lesson))
    print(f"ok: lesson added for {slug}")
    if repeated:
        print(REPEAT_NOTE)
    return 0


def cmd_show(project: str, _args: argparse.Namespace) -> int:
    path = lessons_path(project)
    if not path.is_file():
        print(f"no lessons yet for {project}")
        return 0
    text = read_text(path)
    if text and not text.endswith("\n"):
        text += "\n"
    sys.stdout.write(text)
    return 0


# --- CLI ----------------------------------------------------------------------


class _Parser(argparse.ArgumentParser):
    """Usage errors are one line and exit 2."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise LessonError(f"lessons: {message}; lessons.sh --help")


def build_parser() -> _Parser:
    parser = _Parser(prog="lessons.sh", usage=USAGE_LINE, description=DESCRIPTION, add_help=True)
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add", help="append one lesson line for a verified slice (one line per slug)")
    add.add_argument("slug")
    add.add_argument(
        "text",
        nargs=argparse.REMAINDER,
        help='the one line; a leading "-" needs a quote or a preceding "--"',
    )
    sub.add_parser("show", help="print this project's lessons")
    return parser


def split_project(argv: Sequence[str]) -> tuple[str | None, list[str]]:
    """Extract ``--project P``/``--project=P`` from anywhere; the rest is the command."""
    project: str | None = None
    rest: list[str] = []
    items = list(argv)
    index = 0
    while index < len(items):
        item = items[index]
        if item == "--project":
            if index + 1 >= len(items):
                raise LessonError("--project needs a name; pass --project P")
            project = items[index + 1]
            index += 2
        elif item.startswith("--project="):
            project = item.split("=", 1)[1]
            index += 1
        elif item == "--":
            # Everything after ``--`` is the command's own text, never a project flag.
            rest.extend(items[index:])
            break
        else:
            rest.append(item)
            index += 1
    return project, rest


COMMANDS: Final[dict[str, Callable[[str, argparse.Namespace], int]]] = {
    "add": cmd_add,
    "show": cmd_show,
}


def main(argv: Sequence[str] | None = None) -> int:
    try:
        project_arg, rest = split_project(sys.argv[1:] if argv is None else argv)
        args = build_parser().parse_args(rest)
        project = resolve_project(project_arg)
        return COMMANDS[args.command](project, args)
    except LessonError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    except OSError as err:  # includes StateGuardError; every such message is one line
        print(f"error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
