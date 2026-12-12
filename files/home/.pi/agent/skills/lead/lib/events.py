#!/usr/bin/env python3
"""Typed lead inbox events (v1): the only writer of ``inbox/<slug>.jsonl``.

Schema: ``../schemas/inbox-event.v1.json`` (tests check this module, the schema
and ``extensions/lead-inbox.ts`` agree). ``validate`` rejects unknown fields,
wrong types, bad enums and over-long text. ``append`` writes one JSON line with
a single O_APPEND write; invalid input goes to ``inbox/_rejected.jsonl``
instead. Legacy lines (no ``v``) stay readable via ``read_inbox`` but carry
``legacy: True`` and never wake a lead.

CLI (used by lib.sh ``inbox_append``):
  events.py emit --slug S --kind K --summary TEXT [--source worker|watcher] [--sha X]
"""
from __future__ import annotations

import argparse
import dataclasses
import enum
import json
import os
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

sys.path.insert(0, str(Path(__file__).resolve().parent))
import statepath  # noqa: E402

VERSION: Final = 1


class Kind(str, enum.Enum):
    DONE = "done"
    NEED = "need"
    FAILED = "failed"
    STALLED = "stalled"
    EXITED = "exited"
    IDLE = "idle"
    PROGRESS = "progress"


class Source(str, enum.Enum):
    WORKER = "worker"
    WATCHER = "watcher"


LIMITS: Final[dict[str, int]] = {
    "slug": 16,
    "lead": 64,
    "summary": 200,
    "group": 32,
    "question": 300,
    "options": 4,
    "option": 60,
    "rec": 120,
}

SLUG_RE: Final = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
LEAD_RE: Final = re.compile(r"^[A-Za-z0-9_./:-]*$")
GROUP_RE: Final = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
SHA_RE: Final = re.compile(r"^[0-9a-f]{7,64}$")
UUID_RE: Final = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
CONTROL_RE: Final = re.compile(r"[\x00-\x1f\x7f]")

# Old watcher/report-done kinds → v1 kinds (display only; legacy never wakes).
LEGACY_KINDS: Final[dict[str, Kind]] = {
    "done": Kind.DONE,
    "idle": Kind.IDLE,
    "blocked": Kind.STALLED,
    "error": Kind.FAILED,
    "exited": Kind.EXITED,
    "stall": Kind.STALLED,
    "nudged": Kind.PROGRESS,
}

REJECTED_NAME: Final = "_rejected.jsonl"


class EventError(ValueError):
    """One-line reason that names the fix."""


@dataclasses.dataclass(frozen=True)
class Event:
    v: int
    id: str
    ts: float
    slug: str
    lead: str
    kind: Kind
    summary: str
    group: str | None
    next: bool
    question: str | None
    options: tuple[str, ...]
    rec: str | None
    only_you: bool
    sha: str | None
    ahead: int | None
    dirty: int | None
    source: Source


FIELDS: Final[tuple[str, ...]] = tuple(f.name for f in dataclasses.fields(Event))


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _utf8(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _text(raw: Mapping[str, object], name: str, limit: int, *, nullable: bool) -> str | None:
    value = raw[name]
    if value is None:
        if nullable:
            return None
        raise EventError(f"{name} is required")
    if not isinstance(value, str):
        raise EventError(f"{name} must be a string")
    if not value.strip():
        raise EventError(f"{name} is empty; write one line")
    if CONTROL_RE.search(value):
        raise EventError(f"{name} must be one line (no newlines or control characters)")
    if not _utf8(value):
        raise EventError(f"{name} is not valid UTF-8 text")
    if len(value) > limit:
        raise EventError(f"{name} is {len(value)} chars, max {limit}; shorten it")
    return value


def _count(raw: Mapping[str, object], name: str) -> int | None:
    value = raw[name]
    if value is None:
        return None
    if not _is_int(value) or not isinstance(value, int) or value < 0:
        raise EventError(f"{name} must be an integer >= 0 or null")
    return value


def _bool(raw: Mapping[str, object], name: str) -> bool:
    value = raw[name]
    if not isinstance(value, bool):
        raise EventError(f"{name} must be true or false")
    return value


def validate(raw: object) -> Event:
    """Return a typed Event or raise EventError (strict: every field, nothing extra)."""
    if not isinstance(raw, Mapping):
        raise EventError("event must be a JSON object")
    unknown = sorted(str(k) for k in raw if k not in FIELDS)
    if unknown:
        raise EventError(f"unknown field(s): {', '.join(unknown)}")
    missing = [name for name in FIELDS if name not in raw]
    if missing:
        raise EventError(f"missing field(s): {', '.join(missing)}")

    if raw["v"] != VERSION or not _is_int(raw["v"]):
        raise EventError(f"v must be {VERSION}")
    event_id = raw["id"]
    if not isinstance(event_id, str) or not UUID_RE.fullmatch(event_id):
        raise EventError("id must be a lowercase uuid4")
    ts = raw["ts"]
    if isinstance(ts, bool) or not isinstance(ts, (int, float)) or ts < 0:
        raise EventError("ts must be unix seconds (number >= 0)")
    slug = raw["slug"]
    if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug) or len(slug) > LIMITS["slug"]:
        raise EventError(f"slug must be kebab-case, max {LIMITS['slug']} chars")
    lead = raw["lead"]
    if not isinstance(lead, str) or not LEAD_RE.fullmatch(lead) or len(lead) > LIMITS["lead"]:
        raise EventError("lead must be an hc terminal id or empty")
    try:
        kind = Kind(raw["kind"])
    except ValueError:
        raise EventError(f"kind must be one of: {', '.join(k.value for k in Kind)}") from None
    try:
        source = Source(raw["source"])
    except ValueError:
        raise EventError(f"source must be one of: {', '.join(s.value for s in Source)}") from None

    summary = _text(raw, "summary", LIMITS["summary"], nullable=False)
    assert summary is not None
    group = raw["group"]
    if group is not None and (
        not isinstance(group, str) or not GROUP_RE.fullmatch(group) or len(group) > LIMITS["group"]
    ):
        raise EventError(f"group must be lowercase [a-z0-9_-], max {LIMITS['group']} chars, or null")
    nxt = _bool(raw, "next")
    question = _text(raw, "question", LIMITS["question"], nullable=True)
    rec = _text(raw, "rec", LIMITS["rec"], nullable=True)
    only_you = _bool(raw, "only_you")

    options_raw = raw["options"]
    if not isinstance(options_raw, list):
        raise EventError("options must be a list of strings")
    if len(options_raw) > LIMITS["options"]:
        raise EventError(f"{len(options_raw)} options, max {LIMITS['options']}; drop some")
    options: list[str] = []
    for item in options_raw:
        if not isinstance(item, str) or not item.strip() or CONTROL_RE.search(item) or not _utf8(item):
            raise EventError("each option must be a non-empty one-line string")
        if len(item) > LIMITS["option"]:
            raise EventError(f"option is {len(item)} chars, max {LIMITS['option']}; shorten it")
        options.append(item)

    if kind is Kind.NEED:
        if question is None:
            raise EventError("need requires a question")
        if rec is None:
            raise EventError('need requires --rec "recommended answer"')
    else:
        if question is not None or rec is not None or options or only_you:
            raise EventError("question, rec, options and only_you are only for need")

    sha = raw["sha"]
    if sha is not None and (not isinstance(sha, str) or not SHA_RE.fullmatch(sha)):
        raise EventError("sha must be a lowercase hex commit id or null")

    return Event(
        v=VERSION,
        id=event_id,
        ts=float(ts),
        slug=slug,
        lead=lead,
        kind=kind,
        summary=summary,
        group=group,
        next=nxt,
        question=question,
        options=tuple(options),
        rec=rec,
        only_you=only_you,
        sha=sha,
        ahead=_count(raw, "ahead"),
        dirty=_count(raw, "dirty"),
        source=source,
    )


def to_dict(event: Event) -> dict[str, object]:
    data: dict[str, object] = {}
    for name in FIELDS:
        value = getattr(event, name)
        if isinstance(value, enum.Enum):
            value = value.value
        elif isinstance(value, tuple):
            value = list(value)
        data[name] = value
    return data


def draft(
    slug: str,
    kind: str,
    summary: str,
    *,
    source: str = Source.WORKER.value,
    lead: str = "",
    group: str | None = None,
    next: bool = False,
    question: str | None = None,
    options: Sequence[str] = (),
    rec: str | None = None,
    only_you: bool = False,
    sha: str | None = None,
    ahead: int | None = None,
    dirty: int | None = None,
) -> dict[str, object]:
    """A complete raw event (still unvalidated) with fresh id and ts."""
    return {
        "v": VERSION,
        "id": str(uuid.uuid4()),
        "ts": round(time.time(), 3),
        "slug": slug,
        "lead": lead,
        "kind": kind,
        "summary": summary,
        "group": group,
        "next": next,
        "question": question,
        "options": list(options),
        "rec": rec,
        "only_you": only_you,
        "sha": sha,
        "ahead": ahead,
        "dirty": dirty,
        "source": source,
    }


def state_dir() -> Path:
    raw = os.environ.get("WORKTREE_WATCHERS_DIR")
    return Path(raw) if raw else Path.home() / ".pi/agent/state/worktree-watchers"


def _write_line(path: Path, data: Mapping[str, object]) -> None:
    statepath.guard_write(path)
    directory = path.parent
    if directory.is_symlink() or path.is_symlink():
        raise OSError(f"refuse: symlinked inbox path {path}")
    directory.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(data, separators=(",", ":"), ensure_ascii=False) + "\n").encode()
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)


def append(root: Path, event: Event) -> Path:
    """Append one validated event to ``root/inbox/<slug>.jsonl`` (one atomic write)."""
    path = Path(root) / "inbox" / f"{event.slug}.jsonl"
    _write_line(path, to_dict(event))
    return path


def reject(root: Path, raw: object, reason: str) -> None:
    """Record refused input (never the inbox) so the mistake is visible later."""
    try:
        _write_line(
            Path(root) / "inbox" / REJECTED_NAME,
            {"ts": round(time.time(), 3), "reason": reason, "raw": raw if isinstance(raw, (dict, list, str)) else repr(raw)},
        )
    except (OSError, TypeError, ValueError):
        pass


def submit(root: Path, raw: Mapping[str, object]) -> Event:
    """Validate and append; on failure write ``_rejected.jsonl`` and re-raise EventError."""
    try:
        event = validate(raw)
    except EventError as err:
        reject(root, dict(raw), str(err))
        raise
    append(root, event)
    return event


def normalize(raw: object) -> dict[str, object] | None:
    """Readable view of one inbox line: v1 events as-is, legacy lines mapped (``legacy: True``)."""
    if not isinstance(raw, dict):
        return None
    if raw.get("v") == VERSION:
        try:
            return {**to_dict(validate(raw)), "legacy": False}
        except EventError:
            return None
    kind = LEGACY_KINDS.get(str(raw.get("kind") or ""))
    if kind is None:
        return None
    ts = raw.get("ts")
    return {
        "ts": float(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else 0.0,
        "slug": str(raw.get("slug") or ""),
        "kind": kind.value,
        "summary": str(raw.get("msg") or raw.get("kind") or ""),
        "sha": raw.get("sha") if isinstance(raw.get("sha"), str) else None,
        "legacy": True,
    }


def read_inbox(root: Path, slug: str) -> list[dict[str, object]]:
    """All readable events for one worker, oldest first (bad lines skipped)."""
    path = Path(root) / "inbox" / f"{slug}.jsonl"
    events: list[dict[str, object]] = []
    try:
        if path.is_symlink():
            return events
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return events
    for line in lines:
        try:
            item = normalize(json.loads(line))
        except ValueError:
            continue
        if item is not None:
            events.append(item)
    return events


# --- worker context (state file + git) ---------------------------------------------------------


def load_state(root: Path, slug: str) -> dict[str, object]:
    path = Path(root) / f"{slug}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def lead_of(state: Mapping[str, object]) -> str:
    lead = state.get("lead")
    if isinstance(lead, dict):
        terminal = lead.get("terminal")
        if isinstance(terminal, str):
            return terminal
    return ""


def _git(wt: str, *args: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", wt, *args], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def git_stats(wt: str | None, base: str | None) -> tuple[str | None, int | None, int | None]:
    """(HEAD sha, commits ahead of base, dirty files excluding .herdr-*); None when unknown."""
    if not wt or not Path(wt).is_dir():
        return None, None, None
    sha = _git(wt, "rev-parse", "HEAD")
    ahead_text = _git(wt, "rev-list", "--count", f"{base or 'master'}..HEAD")
    status = _git(wt, "status", "--porcelain")
    dirty = None
    if status is not None:
        dirty = sum(1 for line in status.splitlines() if line.strip() and not line[3:].startswith(".herdr-"))
    ahead = int(ahead_text) if ahead_text and ahead_text.isdigit() else None
    return (sha if sha and SHA_RE.fullmatch(sha) else None), ahead, dirty


def from_state(
    root: Path,
    slug: str,
    kind: str,
    summary: str,
    *,
    source: str,
    with_git: bool = True,
    sha: str | None = None,
    **need: object,
) -> dict[str, object]:
    """Raw event with lead/group/next (and git counts) inherited from the worker state file."""
    state = load_state(root, slug)
    group = state.get("group")
    wt = state.get("worktreePath")
    base = state.get("base")
    git_sha, ahead, dirty = (None, None, None)
    if with_git:
        git_sha, ahead, dirty = git_stats(wt if isinstance(wt, str) else None, base if isinstance(base, str) else None)
    raw = draft(
        slug,
        kind,
        summary,
        source=source,
        lead=lead_of(state),
        group=group if isinstance(group, str) and group else None,
        next=state.get("next") is True,
        sha=sha or git_sha,
        ahead=ahead,
        dirty=dirty,
    )
    raw.update(need)
    return raw


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="events.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    emit = sub.add_parser("emit", help="append one event inheriting lead/group from the worker state")
    emit.add_argument("--slug", required=True)
    emit.add_argument("--kind", required=True)
    emit.add_argument("--summary", required=True)
    emit.add_argument("--source", default=Source.WORKER.value)
    emit.add_argument("--sha")
    args = parser.parse_args(argv)
    root = state_dir()
    raw = from_state(root, args.slug, args.kind, args.summary, source=args.source, sha=args.sha or None)
    try:
        submit(root, raw)
    except EventError as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    except OSError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
