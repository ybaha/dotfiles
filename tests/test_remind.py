"""Tests for files/home/.local/bin/remind. No real systemd, notifications, hc or Telegram involved."""
import datetime as dt
import http.server
import importlib.machinery
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "files" / "home" / ".local" / "bin" / "remind"
FAKE_TOKEN = "123456789:" + "A" * 35


def load_module():
    loader = importlib.machinery.SourceFileLoader("remind_mod", str(SCRIPT))
    spec = importlib.util.spec_from_loader("remind_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


remind = load_module()


class Parsing(unittest.TestCase):
    NOW = dt.datetime(2026, 11, 18, 12, 0, 0)

    def test_durations(self):
        self.assertEqual(remind.parse_duration("2h"), 7200)
        self.assertEqual(remind.parse_duration("90m"), 5400)
        self.assertEqual(remind.parse_duration("1h30m"), 5400)
        self.assertEqual(remind.parse_duration("1d 2h"), 93600)
        self.assertEqual(remind.parse_duration("1.5h"), 5400)

    def test_bad_durations(self):
        for bad in ("5", "", "soon", "2 hours", "h", "0s", "2h later"):
            with self.assertRaises(remind.RemindError, msg=bad):
                remind.parse_duration(bad)

    def test_at_rolls_to_tomorrow_when_past(self):
        self.assertEqual(remind.parse_when("14:30", self.NOW), dt.datetime(2026, 11, 18, 14, 30))
        self.assertEqual(remind.parse_when("09:00", self.NOW), dt.datetime(2026, 11, 19, 9, 0))
        self.assertEqual(remind.parse_when("tomorrow 09:00", self.NOW), dt.datetime(2026, 11, 19, 9, 0))
        self.assertEqual(remind.parse_when("2026-12-01 08:15", self.NOW), dt.datetime(2026, 12, 1, 8, 15))

    def test_bad_at(self):
        for bad in ("25:00", "12:99", "2026-11-17 10:00", "2026-13-01 10:00", "noon"):
            with self.assertRaises(remind.RemindError, msg=bad):
                remind.parse_when(bad, self.NOW)

    def test_unit_quote_escapes_specifiers(self):
        self.assertEqual(remind.unit_quote('a%b"c'), '"a%%b\\"c"')


class FakeTelegram(http.server.BaseHTTPRequestHandler):
    calls: list = []
    updates: list = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        FakeTelegram.calls.append((self.path, body))
        if f"bot{FAKE_TOKEN}/" not in self.path:
            self.send_response(401)
            self.end_headers()
            return
        result = {"ok": True, "result": {"username": "fakebot"}}
        if self.path.endswith("/getUpdates"):
            result["result"] = FakeTelegram.updates
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(result).encode())

    def log_message(self, *a):
        pass


class Cli(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.HTTPServer(("127.0.0.1", 0), FakeTelegram)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        FakeTelegram.calls = []
        FakeTelegram.updates = []
        self.tmp = Path(tempfile.mkdtemp())
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.log = self.tmp / "calls.log"
        for name in ("notify-send", "hc"):
            exe = self.bin / name
            exe.write_text(f'#!/bin/sh\necho "{name} $@" >> {self.log}\n')
            exe.chmod(0o755)
        self.env = {
            **os.environ,
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "REMIND_CONFIG_DIR": str(self.tmp / "config"),
            "REMIND_DATA_DIR": str(self.tmp / "data"),
            "REMIND_UNIT_DIR": str(self.tmp / "units"),
            "REMIND_NO_SYSTEMD": "1",
            "REMIND_TELEGRAM_API": f"http://127.0.0.1:{self.server.server_port}",
        }

    def run_remind(self, *args, stdin=None):
        return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], env=self.env, input=stdin,
                              capture_output=True, text=True, timeout=60)

    def logged(self):
        return self.log.read_text() if self.log.exists() else ""

    def setup_telegram(self):
        r = self.run_remind("token", stdin=FAKE_TOKEN + "\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_remind("setup", "42")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_token_is_private_and_never_printed(self):
        r = self.run_remind("token", stdin=FAKE_TOKEN + "\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(FAKE_TOKEN, r.stdout + r.stderr)
        self.assertIn("@fakebot", r.stdout)
        f = self.tmp / "config" / "telegram-bot-token"
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        self.assertEqual(r.returncode, 0)
        status = self.run_remind("status")
        self.assertNotIn(FAKE_TOKEN, status.stdout)

    def test_rejects_garbage_token(self):
        r = self.run_remind("token", stdin="not-a-token\n")
        self.assertEqual(r.returncode, 1)
        self.assertFalse((self.tmp / "config" / "telegram-bot-token").exists())

    def test_setup_detects_private_chat(self):
        self.run_remind("token", stdin=FAKE_TOKEN + "\n")
        r = self.run_remind("setup")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Send any message", r.stderr)
        FakeTelegram.updates = [
            {"message": {"chat": {"id": -100, "type": "group"}}},
            {"message": {"chat": {"id": 777, "type": "private"}}},
        ]
        r = self.run_remind("setup")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads((self.tmp / "config" / "config.json").read_text())["chat_id"], "777")
        self.assertIn("chat_id=777", FakeTelegram.calls[-1][1])

    def test_schedule_list_cancel(self):
        r = self.run_remind("in", "2h", "check", "the", "deploy")
        self.assertEqual(r.returncode, 0, r.stderr)
        job_id = r.stdout.split()[0]
        ls = self.run_remind("ls", "--json")
        jobs = json.loads(ls.stdout)
        self.assertEqual([j["id"] for j in jobs], [job_id])
        self.assertEqual(jobs[0]["text"], "check the deploy")
        timer = (self.tmp / "units" / f"remind-{job_id}.timer").read_text()
        self.assertIn("Persistent=true", timer)
        self.assertIn("OnCalendar=", timer)
        service = (self.tmp / "units" / f"remind-{job_id}.service").read_text()
        self.assertIn(f"fire {job_id}", service)
        c = self.run_remind("cancel", job_id)
        self.assertEqual(c.returncode, 0, c.stderr)
        self.assertEqual(json.loads(self.run_remind("ls", "--json").stdout), [])
        self.assertFalse((self.tmp / "units" / f"remind-{job_id}.timer").exists())
        self.assertEqual(self.run_remind("cancel", job_id).returncode, 1)

    def test_cancel_rejects_path_ids(self):
        r = self.run_remind("cancel", "../../etc/passwd")
        self.assertEqual(r.returncode, 1)

    def test_fire_reminder_sends_telegram_and_desktop(self):
        self.setup_telegram()
        r = self.run_remind("in", "1s", "stretch", "now")
        job_id = r.stdout.split()[0]
        r = self.run_remind("fire", job_id)
        self.assertEqual(r.returncode, 0, r.stderr)
        sends = [c for c in FakeTelegram.calls if c[0].endswith("/sendMessage") and "stretch" in c[1]]
        self.assertEqual(len(sends), 1)
        self.assertIn("chat_id=42", sends[0][1])
        self.assertIn("notify-send", self.logged())
        self.assertFalse((self.tmp / "data" / "jobs" / f"{job_id}.json").exists())
        self.assertEqual(json.loads((self.tmp / "data" / "done" / f"{job_id}.json").read_text())["status"], "done")

    def test_fire_to_terminal_types_into_it(self):
        r = self.run_remind("in", "1s", "--to", "t7", "--no-telegram", "re-run", "bench")
        job_id = r.stdout.split()[0]
        self.assertEqual(self.run_remind("fire", job_id).returncode, 0)
        self.assertIn("hc send t7 re-run bench", self.logged())

    def test_without_telegram_desktop_still_works(self):
        r = self.run_remind("in", "1s", "x")
        self.assertIn("Telegram not set up", r.stderr)
        fire = self.run_remind("fire", r.stdout.split()[0])
        self.assertEqual(fire.returncode, 0)
        self.assertIn("notify-send", self.logged())

    def test_job_starts_detached_agent_with_report_instructions(self):
        work = self.tmp / "work"
        work.mkdir()
        r = self.run_remind("in", "1s", "--job", "--cwd", str(work), "--no-telegram", "--no-desktop", "fix", "the", "bug")
        self.assertEqual(r.returncode, 0, r.stderr)
        job_id = r.stdout.split()[0]
        fire = self.run_remind("fire", job_id)
        self.assertEqual(fire.returncode, 1)  # no channel enabled to confirm the start
        line = self.logged()
        self.assertIn("hc run", line)
        self.assertIn("--bg --no-parent", line)
        self.assertIn(f"--name job-{job_id}", line)
        self.assertIn(f"--cwd {work}", line)
        self.assertIn("remind notify", line)
        self.assertIn("Task: fix the bug", line)

    def test_failed_job_start_is_reported_not_silent(self):
        (self.bin / "hc").write_text("#!/bin/sh\necho boom >&2\nexit 3\n")
        self.setup_telegram()
        r = self.run_remind("in", "1s", "--job", "--cwd", str(self.tmp), "do", "it")
        job_id = r.stdout.split()[0]
        self.assertEqual(self.run_remind("fire", job_id).returncode, 1)
        texts = [c[1] for c in FakeTelegram.calls if c[0].endswith("/sendMessage") and "could+NOT+start" in c[1]]
        self.assertEqual(len(texts), 1)
        self.assertEqual(json.loads((self.tmp / "data" / "done" / f"{job_id}.json").read_text())["status"], "failed")

    def test_job_and_to_conflict(self):
        r = self.run_remind("in", "1h", "--job", "--to", "t1", "x")
        self.assertEqual(r.returncode, 1)

    def test_notify_exit_code_reflects_delivery(self):
        r = self.run_remind("notify", "--no-desktop", "hello")
        self.assertEqual(r.returncode, 1)  # telegram not set up, desktop disabled
        self.setup_telegram()
        r = self.run_remind("notify", "--no-desktop", "hello")
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
