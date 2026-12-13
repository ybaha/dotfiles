#!/usr/bin/env python3
"""Refuse state writes into the real lead state dir while a test run is active.

A test run that forgot to point ``WORKTREE_WATCHERS_DIR``/``LEDGER_DIR``/``LEAD_*_DIR``
at a temp dir once wrote junk items into the founder's real ledger. ``guard_write``
turns that mistake into one printed line instead of silent damage.

The real root comes from the passwd entry, never ``$HOME``: tests fake ``HOME``.
"""
from __future__ import annotations

import os
import pwd
from pathlib import Path


class StateGuardError(OSError):
    """One-line refusal; an OSError so existing ``except OSError`` handlers print it."""


def real_state_root() -> Path:
    """The founder's real ``~/.pi/agent/state``, resolved through symlinks."""
    home = pwd.getpwuid(os.getuid()).pw_dir
    return Path(os.path.realpath(os.path.join(home, ".pi/agent/state")))


def is_test_run() -> bool:
    """True inside a test suite (``tests/run.sh`` and ``tests/_isolate.py`` set this)."""
    return os.environ.get("PI_LEAD_TEST") == "1"


def guard_write(path: str | os.PathLike[str]) -> None:
    """Raise StateGuardError when a test run would write at or under the real state dir."""
    if not is_test_run():
        return
    root = str(real_state_root())
    target = os.path.realpath(path)
    if target == root or target.startswith(root + os.sep):
        raise StateGuardError(
            f"refuse: test run (PI_LEAD_TEST=1) tried to write the real state dir: {path};"
            " point WORKTREE_WATCHERS_DIR, LEDGER_DIR, LEAD_PLANS_DIR, LEAD_REVIEWS_DIR,"
            " LEAD_LESSONS_DIR at a temp dir"
        )
