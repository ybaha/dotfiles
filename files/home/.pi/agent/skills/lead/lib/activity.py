#!/usr/bin/env python3
"""Is a worker's turn really over? Pi background subagents keep writing files after it ends.

Shared by ``where.py`` (idle workers with subagents still running count as running) and
``watch.py`` (the idle heuristic and the "turn ended" path wait for them instead of
scraping the terminal screen for "N running agents").
"""
from __future__ import annotations

import os
import time
from pathlib import Path

HELPER_FRESH_SECONDS = 180


def helpers_active(worktree: str, now: float | None = None) -> bool:
    """True if the worker's Pi background subagents wrote output recently.

    hc reports a Pi chat as done/idle between turns even while its background
    subagents keep working; their task output files live under
    /tmp/pi-subagents-<uid>/<cwd with / as ->/<session>/tasks/*.output.
    """
    if not worktree:
        return False
    base = Path(os.environ.get("PI_SUBAGENTS_TMP") or f"/tmp/pi-subagents-{os.getuid()}")
    folder = base / worktree.strip("/").replace("/", "-")
    cutoff = (now if now is not None else time.time()) - HELPER_FRESH_SECONDS
    try:
        return any(f.stat().st_mtime >= cutoff for f in folder.glob("*/tasks/*.output"))
    except OSError:
        return False
