"""Test isolation: mark a test run and point every lead state dir at one temp dir.

Import this first in every lead test module (``import _isolate  # noqa: F401``), before
anything reads the environment. Tests that build their own env dicts from ``os.environ``
inherit these values; their explicit overrides still win.

``PI_LEAD_TEST=1`` makes ``lib/statepath.py`` and ``scripts/lib.sh`` refuse writes into the
founder's real ``~/.pi/agent/state`` — the incident this prevents is junk ledger items and a
stray ``testproj.json`` left behind by an earlier test run.
"""
from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path

ROOT: Path = Path(tempfile.mkdtemp(prefix="lead-test-"))
atexit.register(shutil.rmtree, ROOT, True)


def _point(name: str, subdir: str) -> None:
    if os.environ.get(name):
        return
    path = ROOT / subdir
    path.mkdir(parents=True, exist_ok=True)
    os.environ[name] = str(path)


if not os.environ.get("PI_LEAD_TEST"):
    os.environ["PI_LEAD_TEST"] = "1"
os.environ["LEAD_VERIFY_AUTO"] = "0"
_point("WORKTREE_WATCHERS_DIR", "worktree-watchers")
_point("LEDGER_DIR", "ledger")
_point("LEAD_PLANS_DIR", "plans")
_point("LEAD_REVIEWS_DIR", "reviews")
_point("LEAD_LESSONS_DIR", "lessons")
