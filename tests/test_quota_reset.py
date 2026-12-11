"""quota-reset.sh turns quota-status output into a `remind at` time."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "files/home/.pi/agent/skills/remind/scripts/quota-reset.sh"

SAMPLE = """Quota status — 2026-12-11 19:16 CET
================================================================
Claude Pro  live (just now)
  5h: 42% used / 58% left — resets 2026-12-11 22:30 CET
  7d: 29% used / 71% left — resets 2026-12-16 05:00 CET
Cursor IDE proxy  running (just now)
MiniMax coding plan  live (just now)
  current: 0% left — resets 2026-12-11 21:00 CET
  weekly: 100% left — resets 2026-12-14 01:00 CET
OpenCode Go  live (just now)
  5h: 0% used / 100% left — resets 2026-12-12 00:13 CET
  7d: 0% used / 100% left — resets 2026-12-14 01:00 CET
  30d: 0% used / 100% left — resets 2027-01-11 19:01 CET
"""


class QuotaReset(unittest.TestCase):
    def run_script(self, *args, sample=SAMPLE):
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / "fake-quota.sh"
            fake.write_text("#!/usr/bin/env bash\ncat <<'EOF'\n" + sample + "EOF\n")
            fake.chmod(0o755)
            env = {**os.environ, "QUOTA_STATUS_CMD": str(fake)}
            return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=30)

    def test_each_window_picks_its_own_section(self):
        cases = {
            "minimax": "2026-12-11 21:02",
            "minimax-week": "2026-12-14 01:02",
            "claude-5h": "2026-12-11 22:32",
            "claude-7d": "2026-12-16 05:02",
            "opencode-5h": "2026-12-12 00:15",
            "opencode-7d": "2026-12-14 01:02",
            "opencode-30d": "2027-01-11 19:03",
        }
        for name, want in cases.items():
            with self.subTest(name):
                r = self.run_script(name)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(r.stdout.strip(), want)

    def test_slack_option(self):
        r = self.run_script("minimax", "--slack", "10")
        self.assertEqual(r.stdout.strip(), "2026-12-11 21:10")
        r = self.run_script("minimax", "--slack", "0")
        self.assertEqual(r.stdout.strip(), "2026-12-11 21:00")

    def test_missing_provider_fails_clearly(self):
        r = self.run_script("minimax", sample="Quota status\nClaude Pro  live\n  5h: 1% used — resets 2026-12-11 22:30 CET\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no reset time", r.stderr)

    def test_bad_args(self):
        self.assertEqual(self.run_script("nope").returncode, 2)
        self.assertEqual(self.run_script().returncode, 2)
        self.assertEqual(self.run_script("minimax", "--slack", "x").returncode, 2)


if __name__ == "__main__":
    unittest.main()
