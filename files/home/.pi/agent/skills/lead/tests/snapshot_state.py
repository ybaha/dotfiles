#!/usr/bin/env python3
"""Snapshot the founder's real lead state dir so a test run can prove it changed nothing.

The whole tree a lead owns is covered, including the watcher subdirectories
(``worktree-watchers/{inbox,verify,done,status,notified,watch-pid,briefs}/``). A live lead writes
those while tests run, so a difference is not proof of a leak: files that belong to a *registered*
worker -- one with a ``worktree-watchers/<slug>.json`` registration in either snapshot -- are
ignored, and the suite says "re-run to confirm" for the rest. ``inbox/_rejected.jsonl`` belongs to
no single worker and is never ignored.

Usage:
  snapshot_state.py SNAPFILE            write "relpath<TAB>mtime_ns<TAB>size" lines
  snapshot_state.py --compare A B       print "changed: <path>" (max 20), exit 1 on any diff,
                                        exit 2 with one line when A or B is missing/unreadable
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import statepath  # noqa: E402

WATCHERS = "worktree-watchers"
# Every subdir a watcher writes into; the registration files themselves stay top-level.
WATCHER_SUBDIRS: tuple[str, ...] = (
    "inbox", "verify", "done", "status", "notified", "watch-pid", "briefs",
)
SLUG_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")

# (subdir under the state root, recursive?) — the dirs a lead owns.
COVERED: tuple[tuple[str, bool], ...] = (
    ("ledger", True),
    ("plans", True),
    ("reviews", True),
    ("lessons", True),
    (WATCHERS, False),
    *((f"{WATCHERS}/{sub}", True) for sub in WATCHER_SUBDIRS),
)
MAX_LISTED = 20


def _walk(state_root: Path) -> list[Path]:
    found: list[Path] = []
    for name, recursive in COVERED:
        base = state_root / name
        if not base.is_dir():
            continue
        if recursive:
            found.extend(p for p in base.rglob("*") if p.is_file())
        else:
            # Top-level registrations only, so the file set is stable while watchers run.
            found.extend(p for p in base.glob("*.json") if p.is_file())
    return sorted(found)


def slug_of(rel: str) -> str:
    """The worker slug a watcher-state file belongs to, or "" when it belongs to no single worker.

    ``inbox/<slug>.jsonl``, ``verify/<slug>.<ext>``, ``done/<slug>.json``, ``briefs/<slug>.md``
    and the ``status/.<slug>.<pid>`` temp names all reduce to ``<slug>``; ``inbox/_rejected.jsonl``
    and the top-level registrations belong to no single worker.
    """
    parts = Path(rel).parts
    if len(parts) != 3 or parts[0] != WATCHERS or parts[1] not in WATCHER_SUBDIRS:
        return ""
    name = parts[2].lstrip(".").split(".")[0]
    return name if SLUG_RE.match(name) else ""


def registered(rels) -> set[str]:
    """Slugs with a ``worktree-watchers/<slug>.json`` registration among these paths."""
    out: set[str] = set()
    for rel in rels:
        parts = Path(rel).parts
        if len(parts) == 2 and parts[0] == WATCHERS and parts[1].endswith(".json"):
            slug = Path(parts[1]).stem
            if SLUG_RE.match(slug):
                out.add(slug)
    return out


def snapshot(root: Path | None = None) -> dict[str, tuple[int, int]]:
    """relative path -> (mtime_ns, size) for every covered file under ``root`` (default: real)."""
    state_root = statepath.real_state_root() if root is None else Path(root)
    out: dict[str, tuple[int, int]] = {}
    for path in _walk(state_root):
        try:
            info = path.stat()
        except OSError:
            continue
        out[str(path.relative_to(state_root))] = (info.st_mtime_ns, info.st_size)
    return out


def write_snapshot(target: Path, root: Path | None = None) -> None:
    lines = [
        f"{rel}\t{mtime}\t{size}"
        for rel, (mtime, size) in sorted(snapshot(root).items())
    ]
    target.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def read_snapshot(path: Path) -> dict[str, tuple[int, int]] | None:
    """Parsed snapshot, or None when the file is missing/unreadable (an empty snapshot is {})."""
    out: dict[str, tuple[int, int]] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        try:
            out[parts[0]] = (int(parts[1]), int(parts[2]))
        except ValueError:
            continue
    return out


def compare(old: dict[str, tuple[int, int]], new: dict[str, tuple[int, int]]) -> list[str]:
    """Added/changed/removed paths, minus those owned by a worker registered either time."""
    live = registered(old) | registered(new)
    added_or_changed = [path for path, value in new.items() if old.get(path) != value]
    removed = [path for path in old if path not in new]
    return sorted(path for path in added_or_changed + removed if slug_of(path) not in live)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="snapshot_state.py")
    parser.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"))
    parser.add_argument("snapfile", nargs="?")
    args = parser.parse_args(argv)
    if args.compare:
        before, after = Path(args.compare[0]), Path(args.compare[1])
        old = read_snapshot(before)
        if old is None:
            print(f"no baseline snapshot: {before}", file=sys.stderr)
            return 2
        new = read_snapshot(after)
        if new is None:
            print(f"no snapshot to compare: {after}", file=sys.stderr)
            return 2
        changed = compare(old, new)
        for path in changed[:MAX_LISTED]:
            print(f"changed: {path}")
        if len(changed) > MAX_LISTED:
            print(f"changed: ... and {len(changed) - MAX_LISTED} more")
        return 1 if changed else 0
    if not args.snapfile:
        parser.error("SNAPFILE is required (or use --compare BEFORE AFTER)")
    write_snapshot(Path(args.snapfile))
    return 0


if __name__ == "__main__":
    sys.exit(main())
