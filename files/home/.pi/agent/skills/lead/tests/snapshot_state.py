#!/usr/bin/env python3
"""Snapshot the founder's real lead state dir so a test run can prove it changed nothing.

A live lead writes the same tree while tests run, so a difference is not proof of a leak:
the suite says "re-run to confirm". Watcher subdirectories (inbox, status, watch-pid,
notified) are excluded because watchers write them constantly; the top-level
``worktree-watchers/*.json`` registrations are still covered.

Usage:
  snapshot_state.py SNAPFILE            write "relpath<TAB>mtime_ns<TAB>size" lines
  snapshot_state.py --compare A B       print "changed: <path>" (max 20), exit 1 on any diff
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
import statepath  # noqa: E402

# (subdir under the state root, recursive?) — the dirs a lead owns.
COVERED: tuple[tuple[str, bool], ...] = (
    ("ledger", True),
    ("plans", True),
    ("reviews", True),
    ("lessons", True),
    ("worktree-watchers", False),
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
            # Top-level registrations only: inbox/, status/ and friends are live-watcher noise.
            found.extend(p for p in base.glob("*.json") if p.is_file())
    return sorted(found)


def snapshot() -> dict[str, tuple[int, int]]:
    """relative path -> (mtime_ns, size) for every covered file under the real state root."""
    state_root = statepath.real_state_root()
    out: dict[str, tuple[int, int]] = {}
    for path in _walk(state_root):
        try:
            info = path.stat()
        except OSError:
            continue
        out[str(path.relative_to(state_root))] = (info.st_mtime_ns, info.st_size)
    return out


def write_snapshot(target: Path) -> None:
    lines = [f"{rel}\t{mtime}\t{size}" for rel, (mtime, size) in sorted(snapshot().items())]
    target.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def read_snapshot(path: Path) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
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


def compare(before: Path, after: Path) -> list[str]:
    old, new = read_snapshot(before), read_snapshot(after)
    added_or_changed = [path for path, value in new.items() if old.get(path) != value]
    removed = [path for path in old if path not in new]
    return sorted(added_or_changed + removed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="snapshot_state.py")
    parser.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"))
    parser.add_argument("snapfile", nargs="?")
    args = parser.parse_args(argv)
    if args.compare:
        changed = compare(Path(args.compare[0]), Path(args.compare[1]))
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
