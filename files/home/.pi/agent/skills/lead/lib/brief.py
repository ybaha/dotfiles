#!/usr/bin/env python3
"""Machine-readable brief header: parse, validate, pin the base sha.

A brief may open with YAML-subset front matter: the first line is exactly ``---``,
then one ``key: value`` per line, then a closing ``---`` line. Blank lines and
full-line ``#`` comments are allowed inside; a `` # comment`` after a value is
dropped outside quotes. Scalars are bare, ``"double"`` (``\\"`` allowed) or
``'single'``; lists are flow style ``[a, "b c"]``.

``parse`` returns ``(None, text)`` for a brief without front matter, so briefs
written before this existed keep working: ``spawn.sh`` prints a note and
``verify`` then only checks commits and a clean tree.

Schema: ``../schemas/brief-header.v1.json`` (tests assert it matches the dataclass).

CLI (used by scripts/spawn.sh):
  brief.py check FILE [--slug S] [--roles FILE]  # header as compact JSON, or null
  brief.py pin FILE --base SHA --out PATH [--worktree W --main M --branch B]
"""
from __future__ import annotations

import argparse
import dataclasses
import enum
import json
import os
import re
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Final

sys.path.insert(0, str(Path(__file__).resolve().parent))
import statepath  # noqa: E402

SLUG_MAX: Final = 16
GROUP_MAX: Final = 32
SLUG_RE: Final = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
BASE_RE: Final = re.compile(r"^[0-9a-f]{7,40}$")
GROUP_RE: Final = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

KEYS: Final[tuple[str, ...]] = ("slug", "base", "files", "check", "blocked_by", "group", "role", "kind")
KEY_HINTS: Final[dict[str, str]] = {
    "slug": "slug: <kebab-slug>",
    "base": 'base: ""',
    "files": "files: [<glob>]",
    "check": 'check: "<one command>"',
    "blocked_by": "blocked_by: []",
    "group": 'group: ""',
    "role": "role: impl",
    "kind": "kind: code",
}


class Kind(str, enum.Enum):
    CODE = "code"
    RESEARCH = "research"
    REVIEW = "review"


class BriefError(ValueError):
    """One-line reason that names the fix."""


@dataclasses.dataclass(frozen=True)
class BriefHeader:
    slug: str
    base: str
    files: tuple[str, ...]
    check: str
    blocked_by: tuple[str, ...]
    group: str
    role: str
    kind: Kind


def to_dict(header: BriefHeader) -> dict[str, object]:
    """JSON-ready header: lists as lists, kind as its plain string."""
    return {
        "slug": header.slug,
        "base": header.base,
        "files": list(header.files),
        "check": header.check,
        "blocked_by": list(header.blocked_by),
        "group": header.group,
        "role": header.role,
        "kind": header.kind.value,
    }


# --- parsing ------------------------------------------------------------------


def _strip_comment(value: str) -> str:
    """Drop a trailing `` # comment``; a ``#`` inside quotes is part of the value."""
    out: list[str] = []
    quote = ""
    index = 0
    while index < len(value):
        char = value[index]
        if quote == '"' and char == "\\" and index + 1 < len(value):
            out.append(value[index : index + 2])
            index += 2
            continue
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == "#" and (index == 0 or value[index - 1] in " \t"):
            break
        out.append(char)
        index += 1
    return "".join(out).rstrip()


def _quoted(text: str, line: int) -> tuple[str, str]:
    """(unquoted text, rest after the closing quote) for a value that starts with a quote."""
    quote = text[0]
    out: list[str] = []
    index = 1
    while index < len(text):
        char = text[index]
        if quote == '"' and char == "\\" and index + 1 < len(text):
            escaped = text[index + 1]
            if escaped not in ('"', "\\"):
                raise BriefError(
                    f"brief header: line {line} uses the escape '\\{escaped}'; "
                    'only an escaped quote or an escaped backslash work inside double quotes'
                )
            out.append(escaped)
            index += 2
            continue
        if char == quote:
            return "".join(out), text[index + 1 :]
        out.append(char)
        index += 1
    raise BriefError(f"brief header: line {line} opens a {quote} quote and never closes it; close it")


def _parse_scalar(raw: str, key: str, line: int) -> str:
    text = _strip_comment(raw).strip()
    if not text:
        return ""
    if text[0] in "\"'":
        value, rest = _quoted(text, line)
        if rest.strip():
            raise BriefError(
                f"brief header: line {line} has text after the quoted {key} value ('{rest.strip()}');"
                " keep the quote last"
            )
        return value
    return text


def _split_flow(inner: str, line: int) -> list[str]:
    """Split a flow list body on commas that sit outside quotes."""
    pieces: list[str] = []
    current: list[str] = []
    quote = ""
    index = 0
    while index < len(inner):
        char = inner[index]
        if quote == '"' and char == "\\" and index + 1 < len(inner):
            current.append(inner[index : index + 2])
            index += 2
            continue
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == ",":
            pieces.append("".join(current))
            current = []
            index += 1
            continue
        current.append(char)
        index += 1
    if quote:
        raise BriefError(f"brief header: line {line} opens a {quote} quote and never closes it; close it")
    pieces.append("".join(current))
    return pieces


def _parse_list(raw: str, key: str, line: int) -> tuple[str, ...]:
    text = _strip_comment(raw).strip()
    if not text:
        return ()
    if not text.startswith("["):
        raise BriefError(f"brief header: {key} must be a flow list like [a, b]; got '{text}' on line {line}")
    if not text.endswith("]"):
        raise BriefError(f"brief header: line {line} opens '[' and never closes it; write {key}: [a, b]")
    inner = text[1:-1]
    if not inner.strip():
        return ()
    items: list[str] = []
    for piece in _split_flow(inner, line):
        item = piece.strip()
        if not item:
            raise BriefError(f"brief header: {key} has an empty entry on line {line}; drop the extra comma")
        items.append(_parse_scalar(item, key, line))
    return tuple(items)


def parse(text: str) -> tuple[BriefHeader | None, str]:
    """(validated header, body after the closing ``---``); ``(None, text)`` without front matter."""
    lines = text.split("\n")
    if not lines or lines[0].rstrip("\r") != "---":
        return None, text
    entries: dict[str, str] = {}
    line_of: dict[str, int] = {}
    index = 1
    closed = False
    while index < len(lines):
        line = lines[index].rstrip("\r")
        index += 1
        if line.strip() == "---":
            closed = True
            break
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, separator, value = line.partition(":")
        key = key.strip()
        if not separator or not key:
            raise BriefError(
                f"brief header: line {index} is not 'key: value'; write one 'key: value' per line (# starts a comment)"
            )
        if key not in KEYS:
            raise BriefError(f"brief header: unknown key '{key}'; allowed: {', '.join(KEYS)}")
        if key in entries:
            raise BriefError(f"brief header: duplicate key '{key}' on line {index}; keep one '{key}:' line")
        entries[key] = value
        line_of[key] = index
    if not closed:
        raise BriefError("brief header: front matter is not closed; end it with a line '---'")
    body = "\n".join(lines[index:])
    for key in KEYS:
        if key not in entries:
            raise BriefError(f"brief header: missing key '{key}'; add it ({KEY_HINTS[key]})")

    kind_text = _parse_scalar(entries["kind"], "kind", line_of["kind"])
    try:
        kind = Kind(kind_text)
    except ValueError:
        kinds = ", ".join(item.value for item in Kind)
        raise BriefError(
            f"brief header: kind '{kind_text}' is not one of {kinds};"
            " use kind: code (commits and a check, both required) or kind: research / kind: review"
            " (neither is required)"
        ) from None
    header = BriefHeader(
        slug=_parse_scalar(entries["slug"], "slug", line_of["slug"]),
        base=_parse_scalar(entries["base"], "base", line_of["base"]),
        files=_parse_list(entries["files"], "files", line_of["files"]),
        check=_parse_scalar(entries["check"], "check", line_of["check"]),
        blocked_by=_parse_list(entries["blocked_by"], "blocked_by", line_of["blocked_by"]),
        group=_parse_scalar(entries["group"], "group", line_of["group"]),
        role=_parse_scalar(entries["role"], "role", line_of["role"]),
        kind=kind,
    )
    _validate(header, None)
    return header, body


# --- validation ---------------------------------------------------------------


def _validate(header: BriefHeader, roles: set[str] | None) -> None:
    if not SLUG_RE.match(header.slug) or len(header.slug) > SLUG_MAX:
        raise BriefError(
            f"brief header: slug '{header.slug}' is not kebab-case (a-z, 0-9, single dashes, max {SLUG_MAX});"
            " use e.g. 'fix-parser'"
        )
    if header.base and not BASE_RE.match(header.base):
        raise BriefError(
            f"brief header: base '{header.base}' is not a commit sha (7-40 lowercase hex);"
            ' leave it "" and spawn.sh pins the branch tip'
        )
    if header.kind is Kind.CODE and not header.files:
        raise BriefError("brief header: files is empty; list the globs this worker may touch (files: [src/x/**])")
    for item in header.files:
        if not item:
            raise BriefError("brief header: files has an empty entry; drop the extra comma")
        if item.startswith("/") or item.startswith("~"):
            raise BriefError(f"brief header: files entry '{item}' is absolute; use a path relative to the worktree")
        if ".." in item.split("/"):
            raise BriefError(f"brief header: files entry '{item}' contains '..'; keep paths inside the worktree")
    if header.kind is Kind.CODE and not header.check:
        raise BriefError(
            'brief header: check is empty; kind: code needs one command that proves it works (check: "pytest -q")'
        )
    for item in header.blocked_by:
        if not SLUG_RE.match(item) or len(item) > SLUG_MAX:
            raise BriefError(
                f"brief header: blocked_by entry '{item}' is not a kebab-case slug (max {SLUG_MAX});"
                " list the slugs of the workers this one waits for"
            )
        if item == header.slug:
            raise BriefError(f"brief header: blocked_by lists '{item}' itself; a worker cannot block itself, drop it")
    if header.group and (not GROUP_RE.match(header.group) or len(header.group) > GROUP_MAX):
        raise BriefError(
            f"brief header: group '{header.group}' is not lowercase a-z0-9_- (max {GROUP_MAX});"
            ' leave it "" for a solo worker'
        )
    if roles is not None and header.role and header.role not in roles:
        raise BriefError(
            f"brief header: role '{header.role}' is not in roles.conf;"
            f" use one of {', '.join(sorted(roles))} or add a '{header.role} <model-id>' line"
        )


def validate_for_spawn(header: BriefHeader, slug: str | None, roles: set[str] | None) -> None:
    """Full validation plus the spawn-time check that header and ``--slug`` agree."""
    _validate(header, roles)
    if slug is not None and header.slug != slug:
        raise BriefError(f"brief header: slug '{header.slug}' does not match --slug '{slug}'; make them equal")


def read_roles(path: str | os.PathLike[str]) -> set[str]:
    """The role names in a roles.conf: first column of every line that is not blank or ``#``."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as err:
        raise BriefError(f"brief header: cannot read the roles file {path}: {err.strerror}") from err
    roles: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        columns = stripped.split()
        if columns:
            roles.add(columns[0])
    return roles


# --- pinning and file globs ---------------------------------------------------

WHERE_MARKER: Final = "## Where you work (added by spawn.sh)"


def where_section(worktree: str, main: str, branch: str) -> str:
    """The block ``spawn.sh`` adds: where the worker writes, and that the main checkout is read-only."""
    return (
        f"{WHERE_MARKER}\n"
        f"- Your worktree: `{worktree}` (branch `{branch}`). Create, edit and commit files only here."
        " Use paths relative to it.\n"
        f"- The main checkout `{main}` is read-only for you: you may read files there (for example"
        " untracked data the brief points to), but never create, edit or delete anything in it."
        f" If the brief gives an absolute path inside `{main}` for a file you must change, change the"
        " same relative path inside your worktree instead.\n\n"
    )


def _strip_where_section(text: str) -> str:
    """``text`` without a ``WHERE_MARKER`` block, so a respawn replaces it instead of adding one."""
    if WHERE_MARKER not in text:
        return text
    lines = text.split("\n")
    kept: list[str] = []
    index = 0
    while index < len(lines):
        if lines[index].rstrip("\r").strip() != WHERE_MARKER:
            kept.append(lines[index])
            index += 1
            continue
        index += 1
        while index < len(lines):
            line = lines[index]
            index += 1
            if not line.strip():  # the blank line that closes the section
                break
    return "\n".join(kept)


def with_where_section(text: str, worktree: str, main: str, branch: str) -> str:
    """``text`` with the worktree section right after the header block (or first, without a header).

    Idempotent: the section already there is removed before the new one goes in, so pinning the same
    brief twice (a respawn pins the pristine base brief) never leaves two of them.
    """
    body = _strip_where_section(text)
    newline = "\r\n" if "\r\n" in body else "\n"
    section = where_section(worktree, main, branch)
    if newline != "\n":
        section = section.replace("\n", newline)
    lines = [line.rstrip("\r") for line in body.split("\n")]
    closing = -1
    if lines and lines[0] == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                closing = index
                break
    if closing < 0:
        return section + body.lstrip("\r\n")
    head = newline.join(lines[: closing + 1])
    rest = newline.join(lines[closing + 1 :]).lstrip("\r\n")
    return f"{head}{newline}{newline}{section}{rest}"


def pin(text: str, base_sha: str, *, worktree: str = "", main: str = "", branch: str = "") -> str:
    """``text`` with its header ``base:`` value replaced by ``base_sha``; every other byte kept.

    Only the ``base`` line changes (a trailing comment on it belongs to the old value and goes),
    and it keeps its own line ending: a CRLF brief stays CRLF. A brief without front matter is
    returned unchanged.

    With ``worktree``, ``main`` and ``branch`` it also carries one ``WHERE_MARKER`` section that says
    where the worker writes and that the main checkout is read-only; pinning again replaces that
    section instead of stacking a second one.
    """
    pinned = _pin_base(text, base_sha)
    if worktree and main and branch:
        return with_where_section(pinned, worktree, main, branch)
    return pinned


def _pin_base(text: str, base_sha: str) -> str:
    """``pin`` without the worktree section: the header's ``base:`` line points at ``base_sha``."""
    if parse(text)[0] is None:
        return text
    if not BASE_RE.match(base_sha):
        raise BriefError(f"brief header: base '{base_sha}' is not a commit sha (7-40 lowercase hex); pass a full sha")
    lines = text.split("\n")
    for index in range(1, len(lines)):
        ending = "\r" if lines[index].endswith("\r") else ""
        if lines[index].rstrip("\r").strip() == "---":
            break
        key, separator, _value = lines[index].partition(":")
        if separator and key.strip() == "base":
            lines[index] = f"base: {base_sha}{ending}"
            return "\n".join(lines)
    raise BriefError('brief header: base is missing; add base: "" so spawn.sh can pin it')


def _glob_regex(pattern: str) -> str:
    """Regex for one glob: ``**`` spans path segments, ``*`` and ``?`` never match ``/``."""
    out: list[str] = []
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "*":
            end = index
            while end < len(pattern) and pattern[end] == "*":
                end += 1
            if end - index >= 2 and end < len(pattern) and pattern[end] == "/":
                out.append(r"(?:[^/]+/)*")  # zero or more whole segments
                index = end + 1
                continue
            out.append(r".*" if end - index >= 2 else r"[^/]*")
            index = end
            continue
        out.append(r"[^/]" if char == "?" else re.escape(char))
        index += 1
    return "".join(out)


def glob_match(path: str, pattern: str) -> bool:
    """True when a repo-relative ``path`` matches a ``files`` glob from a brief header."""
    return re.fullmatch(_glob_regex(pattern), path) is not None


# --- CLI ----------------------------------------------------------------------


def _read_text(path: str) -> str:
    """The brief exactly as written on disk (no newline translation) or one line naming the fix."""
    try:
        with open(path, encoding="utf-8", newline="") as handle:
            return handle.read()
    except UnicodeDecodeError as err:
        raise BriefError(f"brief header: {path} is not UTF-8 text; save it as UTF-8") from err


def _check(path: str, slug: str | None, roles_file: str | None) -> int:
    text = _read_text(path)
    header, _body = parse(text)
    if header is None:
        print("null")
        return 0
    validate_for_spawn(header, slug, read_roles(roles_file) if roles_file else None)
    print(json.dumps(to_dict(header), separators=(",", ":"), ensure_ascii=False))
    return 0


def _pin(path: str, base_sha: str, out_path: str, worktree: str, main: str, branch: str) -> int:
    pinned = pin(_read_text(path), base_sha, worktree=worktree, main=main, branch=branch)
    out = Path(out_path)
    statepath.guard_write(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    handle_fd, tmp_name = tempfile.mkstemp(prefix=f".{out.name}.", dir=str(out.parent))
    try:
        with os.fdopen(handle_fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(pinned)
        os.replace(tmp_name, out)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    print(out)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="brief.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    check = sub.add_parser("check", help="validate a brief header and print it as compact JSON")
    check.add_argument("file")
    check.add_argument("--slug", help="the --slug spawn.sh was called with")
    check.add_argument("--roles", help="roles.conf; header roles must be listed there")
    pin_cmd = sub.add_parser("pin", help="write the brief with base pinned to a commit sha")
    pin_cmd.add_argument("file")
    pin_cmd.add_argument("--base", required=True)
    pin_cmd.add_argument("--out", required=True)
    pin_cmd.add_argument("--worktree", default="", help="the worker's worktree path (adds the where-you-work section)")
    pin_cmd.add_argument("--main", default="", help="the main checkout path, read-only for the worker")
    pin_cmd.add_argument("--branch", default="", help="the worker's branch")
    args = parser.parse_args(argv)
    where = (args.worktree, args.main, args.branch) if args.cmd == "pin" else ("", "", "")
    if any(where) and not all(where):
        parser.error("--worktree, --main and --branch go together")
    try:
        if args.cmd == "check":
            return _check(args.file, args.slug, args.roles)
        return _pin(args.file, args.base, args.out, *where)
    except (BriefError, OSError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
