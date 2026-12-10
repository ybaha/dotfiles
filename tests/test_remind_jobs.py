"""Tests for remind job commands. No real systemd, hc, or pi."""
from __future__ import annotations

import datetime as dt
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "files" / "home" / ".local" / "bin" / "remind"

FAKE_HC_PY = textwrap.dedent(
    '''\
    #!/usr/bin/env python3
    import json, os, sys, time
    from pathlib import Path

    state_path = Path(os.environ["FAKE_HC_STATE"])
    log_path = Path(os.environ["FAKE_HC_LOG"])

    def log(*parts):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a") as f:
            f.write(" ".join(parts) + "\\n")

    def load():
        if state_path.is_file():
            return json.loads(state_path.read_text())
        return {"terminals": {}}

    def save(data):
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(data))

    def find(data, target):
        terms = data.get("terminals", {})
        if target in terms:
            return terms[target]
        for addr, t in terms.items():
            if t.get("name") == target:
                return t
        return None

    def label_ok(labels, spec):
        if spec is None:
            return True
        k, _, v = spec.partition("=")
        return labels.get(k) == v

    argv = sys.argv[1:]
    log("hc", *argv)
    cmd = argv[0] if argv else ""
    data = load()
    if cmd == "run":
        name, labels, cwd = "", {}, ""
        i = 1
        while i < len(argv):
            if argv[i] == "--name" and i + 1 < len(argv):
                name = argv[i + 1]; i += 2; continue
            if argv[i] == "--cwd" and i + 1 < len(argv):
                cwd = argv[i + 1]; i += 2; continue
            if argv[i] == "--label" and i + 1 < len(argv):
                k, _, v = argv[i + 1].partition("=")
                labels[k] = v; i += 2; continue
            if argv[i] == "pi":
                break
            i += 1
        addr = os.environ.get("FAKE_HC_RUN_ADDRESS", "t9")
        data.setdefault("terminals", {})[addr] = {
            "address": addr, "name": name, "state": "live", "cwd": cwd,
            "labels": labels, "status": {"state": "working"},
            "created_ms": int(time.time() * 1000),
        }
        save(data)
        print(json.dumps({"address": addr, "name": name}))
        raise SystemExit(0)
    if cmd == "get":
        pos = [a for a in argv[1:] if a != "--json"]
        target = pos[0] if pos else ""
        t = find(data, target)
        if not t:
            raise SystemExit(1)
        print(json.dumps(t))
        raise SystemExit(0)
    if cmd == "ls":
        label_spec = None
        i = 1
        while i < len(argv):
            if argv[i] == "--label" and i + 1 < len(argv):
                label_spec = argv[i + 1]
                i += 2
                continue
            i += 1
        addrs = []
        for addr, t in data.get("terminals", {}).items():
            if label_ok(t.get("labels", {}), label_spec):
                addrs.append(addr)
        print(json.dumps(addrs))
        raise SystemExit(0)
    if cmd == "interrupt":
        raise SystemExit(0)
    if cmd in ("kill", "rm"):
        target = argv[1]
        terms = data.get("terminals", {})
        if target in terms:
            if cmd == "rm":
                del terms[target]
            else:
                terms[target]["status"] = {"state": "done"}
                terms[target]["state"] = "finished"
            save(data)
        raise SystemExit(0)
    raise SystemExit(0)
    '''
)


def load_module():
    loader = importlib.machinery.SourceFileLoader("remind_mod", str(SCRIPT))
    spec = importlib.util.spec_from_loader("remind_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


remind = load_module()


def write_job(tmp: Path, name: str, **overrides: str) -> Path:
    d = tmp / "jobdefs"
    d.mkdir(parents=True, exist_ok=True)
    body = overrides.pop("body", "Check the thing.") if "body" in overrides else "Check the thing."
    lines = {
        "name": name,
        "schedule": "*-*-* 07:30:00",
        "cwd": str(tmp / "work"),
        **overrides,
    }
    (tmp / "work").mkdir(exist_ok=True)
    fm = "---\n" + "\n".join(f"{k}: {v}" for k, v in lines.items()) + "\n---\n" + body + "\n"
    path = d / f"{name}.md"
    path.write_text(fm)
    return path


def write_broken_job(tmp: Path, name: str, extra_line: str = "typo: yes\n") -> Path:
    d = tmp / "jobdefs"
    d.mkdir(parents=True, exist_ok=True)
    (tmp / "work").mkdir(exist_ok=True)
    fm = (
        f"---\nname: {name}\nschedule: *-*-* 07:30:00\ncwd: {tmp / 'work'}\n"
        f"{extra_line}---\nDo work.\n"
    )
    path = d / f"{name}.md"
    path.write_text(fm)
    return path


class JobEnv(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.fake_hc_state = self.tmp / "hc-state.json"
        self.fake_hc_log = self.tmp / "hc.log"
        self.sys_log = self.tmp / "systemctl.log"
        self.systemd_run_log = self.tmp / "systemd-run.log"
        hc = self.bin / "hc"
        hc.write_text(FAKE_HC_PY)
        hc.chmod(0o755)
        for name, body in (
            ("notify-send", "#!/bin/sh\necho notify-send $@ >>" + str(self.tmp / "notify.log") + "\n"),
            ("systemd-analyze", '#!/bin/sh\nif echo "$@" | grep -q bogus; then exit 1; fi\nexit 0\n'),
            ("systemctl", textwrap.dedent(f'''#!/bin/sh
            echo "systemctl $@" >> {self.sys_log}
            case "$1 $2" in
              "show"*) echo "Mon 2026-01-01 07:30:00 UTC";;
            esac
            exit 0
            ''')),
            ("systemd-run", "#!/bin/sh\necho systemd-run $@ >>" + str(self.systemd_run_log) + "\n"),
            ("journalctl", '#!/bin/sh\nexit 0\n'),
        ):
            p = self.bin / name
            p.write_text(body)
            p.chmod(0o755)
        quota = self.bin / "quota"
        quota.write_text('#!/bin/sh\necho "Claude"\necho "  5h: 10% used"\n')
        quota.chmod(0o755)
        self._saved_env = {k: os.environ.get(k) for k in (
            "REMIND_CONFIG_DIR", "REMIND_DATA_DIR", "REMIND_UNIT_DIR", "REMIND_JOBDEFS_DIR",
            "REMIND_JOB_RUNS_DIR", "REMIND_NO_SYSTEMD", "REMIND_QUOTA_CMD", "FAKE_HC_STATE", "FAKE_HC_LOG",
            "PATH",
        )}
        self.env = {
            **os.environ,
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "REMIND_CONFIG_DIR": str(self.tmp / "config"),
            "REMIND_DATA_DIR": str(self.tmp / "data"),
            "REMIND_UNIT_DIR": str(self.tmp / "units"),
            "REMIND_JOBDEFS_DIR": str(self.tmp / "jobdefs"),
            "REMIND_JOB_RUNS_DIR": str(self.tmp / "runs"),
            "REMIND_NO_SYSTEMD": "0",
            "REMIND_QUOTA_CMD": str(quota),
            "FAKE_HC_STATE": str(self.fake_hc_state),
            "FAKE_HC_LOG": str(self.fake_hc_log),
        }
        for key, val in self.env.items():
            if key.startswith("REMIND_") or key.startswith("FAKE_") or key == "PATH":
                os.environ[key] = val

    def tearDown(self):
        for key, val in self._saved_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val

    def run_remind(self, *args):
        return subprocess.run(
            [sys.executable, "-I", str(SCRIPT), *args],
            env=self.env, capture_output=True, text=True, timeout=60,
        )

    def script_realpath(self) -> str:
        return os.path.realpath(SCRIPT)

    def seed_job_units(self, name: str) -> None:
        u = self.tmp / "units"
        u.mkdir(parents=True, exist_ok=True)
        (u / f"remind-job-{name}.service").write_text("[Service]\n")
        (u / f"remind-job-{name}.timer").write_text("[Timer]\n")


class ParseTests(JobEnv):
    def test_parse_defaults(self):
        write_job(self.tmp, "nightly")
        j = remind.parse_jobfile(self.tmp / "jobdefs" / "nightly.md")
        self.assertEqual(j["model"], remind.JOB_DEFAULT_MODEL)
        self.assertEqual(j["notify"], "on-action")
        self.assertEqual(j["max_quota_used"], 85)
        self.assertTrue(j["enabled"])

    def test_validation_errors(self):
        d = self.tmp / "jobdefs"
        d.mkdir(parents=True)
        (d / "Capital.md").write_text("---\nname: Capital\nschedule: *-*-* 07:30:00\ncwd: /tmp\n---\nbody\n")
        with self.assertRaises(remind.RemindError):
            remind.parse_jobfile(d / "Capital.md")
        p = write_job(self.tmp, "x")
        txt = p.read_text().replace("name: x", "name: y")
        p.write_text(txt)
        with self.assertRaises(remind.RemindError):
            remind.parse_jobfile(p)
        write_job(self.tmp, "empty", body="")
        (self.tmp / "jobdefs" / "empty.md").write_text(
            (self.tmp / "jobdefs" / "empty.md").read_text().replace("Check the thing.", "")
        )
        with self.assertRaises(remind.RemindError):
            remind.parse_jobfile(self.tmp / "jobdefs" / "empty.md")
        p = write_job(self.tmp, "bogus", schedule="bogus")
        with self.assertRaises(remind.RemindError):
            remind.parse_jobfile(p)


class UnitTextTests(JobEnv):
    def test_service_execstart_quotes_script_only(self):
        write_job(self.tmp, "nightly")
        r = self.run_remind("job", "install", "nightly")
        self.assertEqual(r.returncode, 0, r.stderr)
        script = self.script_realpath()
        service = (self.tmp / "units" / "remind-job-nightly.service").read_text()
        self.assertIn(f'ExecStart="{script}" job run nightly', service)
        self.assertNotIn(f'ExecStart="{script} job run', service)
        timer = (self.tmp / "units" / "remind-job-nightly.timer").read_text()
        self.assertIn("OnCalendar=*-*-* 07:30:00", timer)
        self.assertIn("Persistent=true", timer)


class InstallStaleTests(JobEnv):
    def test_install_all_removes_stale_and_disabled_second_unchanged(self):
        write_job(self.tmp, "keep")
        write_job(self.tmp, "was")
        write_job(self.tmp, "off", enabled="false")
        r1 = self.run_remind("job", "install", "--all")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertTrue((self.tmp / "units" / "remind-job-was.timer").is_file())
        (self.tmp / "jobdefs" / "was.md").unlink()
        legacy = self.tmp / "units" / "remind-deadbeef.timer"
        legacy.write_text("[Timer]\n# legacy one-shot reminder\n")
        write_job(self.tmp, "dis")
        self.run_remind("job", "install", "dis")
        dis_path = self.tmp / "jobdefs" / "dis.md"
        txt = dis_path.read_text()
        if "enabled:" not in txt:
            txt = txt.replace("cwd:", "enabled: false\ncwd:", 1)
        else:
            txt = txt.replace("enabled: true", "enabled: false")
        dis_path.write_text(txt)
        r2 = self.run_remind("job", "install", "--all")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertFalse((self.tmp / "units" / "remind-job-was.timer").exists())
        self.assertFalse((self.tmp / "units" / "remind-job-dis.timer").exists())
        self.assertTrue(legacy.is_file())
        log = self.sys_log.read_text()
        self.assertIn("disable --now remind-job-was.timer", log)
        self.assertIn("disable --now remind-job-dis.timer", log)
        before = self.sys_log.read_text()
        r3 = self.run_remind("job", "install", "--all")
        self.assertIn("unchanged", r3.stdout)
        after = self.sys_log.read_text()
        self.assertNotIn("daemon-reload", after[len(before):])


class PauseResumeTests(JobEnv):
    def test_pause_resume_and_run_skip(self):
        write_job(self.tmp, "nightly")
        self.run_remind("job", "install", "nightly")
        r_pause = self.run_remind("job", "pause", "nightly")
        self.assertEqual(r_pause.returncode, 0, r_pause.stderr)
        self.assertTrue(remind.job_paused_path("nightly").is_file())
        self.assertIn("disable --now remind-job-nightly.timer", self.sys_log.read_text())
        r_skip = self.run_remind("job", "run", "nightly")
        self.assertIn("skipped: paused", r_skip.stdout)
        hist = remind.read_job_history("nightly")
        self.assertEqual(hist[-1]["status"], "skipped: paused")
        r_resume = self.run_remind("job", "resume", "nightly")
        self.assertEqual(r_resume.returncode, 0, r_resume.stderr)
        self.assertFalse(remind.job_paused_path("nightly").exists())
        self.assertIn("enable --now remind-job-nightly.timer", self.sys_log.read_text())
        r_run = self.run_remind("job", "run", "nightly", "--now")
        self.assertIn("started nightly", r_run.stdout)


class InvalidInstallTests(JobEnv):
    def test_install_invalid_raises_and_keeps_units(self):
        write_broken_job(self.tmp, "broken")
        self.seed_job_units("broken")
        r = self.run_remind("job", "install", "broken")
        self.assertEqual(r.returncode, 1)
        self.assertTrue((self.tmp / "units" / "remind-job-broken.timer").is_file())
        r_ls = self.run_remind("job", "ls")
        self.assertIn("invalid", r_ls.stdout)


class QuotaDisabledDryTests(JobEnv):
    def test_quota_skip_notifies_once(self):
        write_job(self.tmp, "nightly", max_quota_used="85")
        (self.bin / "quota").write_text('#!/bin/sh\necho Claude\necho "  5h: 90% used"\n')
        r = self.run_remind("job", "run", "nightly", "--now")
        self.assertEqual(r.returncode, 0)
        self.assertIn("skipped: quota", r.stdout)
        self.assertTrue((self.tmp / "notify.log").exists())
        r2 = self.run_remind("job", "run", "nightly", "--now")
        self.assertEqual(r2.returncode, 0)
        self.assertEqual(self.tmp.joinpath("notify.log").read_text().count("notify-send"), 1)
        hc_log = Path(self.env["FAKE_HC_LOG"])
        if hc_log.is_file():
            self.assertNotIn("hc run", hc_log.read_text())

    def test_quota_unknown_proceeds(self):
        write_job(self.tmp, "nightly")
        (self.bin / "quota").write_text("#!/bin/sh\nexit 1\n")
        r = self.run_remind("job", "run", "nightly", "--now")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("started nightly", r.stdout)
        self.assertIn("hc run", Path(self.env["FAKE_HC_LOG"]).read_text())

    def test_disabled_without_now(self):
        write_job(self.tmp, "nightly", enabled="false")
        r = self.run_remind("job", "run", "nightly")
        self.assertIn("skipped: disabled", r.stdout)
        r2 = self.run_remind("job", "run", "nightly", "--now")
        self.assertIn("started", r2.stdout)

    def test_dry_run(self):
        write_job(self.tmp, "nightly", enabled="false")
        r = self.run_remind("job", "run", "nightly", "--dry-run")
        self.assertIn("--- prompt ---", r.stdout)
        self.assertIn("(dry run", r.stdout)
        self.assertFalse((self.tmp / "data" / "job-history" / "nightly.jsonl").exists())


class InstallRunTests(JobEnv):
    def test_job_run_writes_history_and_systemd_run(self):
        write_job(self.tmp, "nightly")
        r = self.run_remind("job", "run", "nightly", "--now")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("started nightly", r.stdout)
        hist = remind.read_job_history("nightly")
        self.assertEqual(hist[-1]["event"], "start")
        hc_log = Path(self.env["FAKE_HC_LOG"]).read_text()
        self.assertIn("--bg", hc_log)
        self.assertIn("--no-parent", hc_log)
        self.assertIn("--label remind.job=nightly", hc_log)
        self.assertIn("job-nightly-", hc_log)
        sr = self.systemd_run_log.read_text()
        self.assertIn("--on-active=2700s", sr)
        self.assertIn("job reap nightly", sr)

    def test_overlap_skip(self):
        write_job(self.tmp, "nightly")
        now = dt.datetime.now().replace(microsecond=0)
        run = now.strftime("%Y%m%d-%H%M%S")
        self.fake_hc_state.write_text(json.dumps({
            "terminals": {
                "t1": {
                    "address": "t1", "name": "job-nightly-20261210", "state": "live",
                    "labels": {"remind.job": "nightly", "remind.run": run},
                    "status": {"state": "working"},
                    "created_ms": 1,
                }
            }
        }))
        hist = self.tmp / "data" / "job-history" / "nightly.jsonl"
        hist.parent.mkdir(parents=True, exist_ok=True)
        hist.write_text(json.dumps({
            "ts": now.isoformat(timespec="seconds"), "run": run, "event": "start",
            "terminal": "job-nightly-20261210", "address": "t1",
        }) + "\n")
        r = self.run_remind("job", "run", "nightly")
        self.assertEqual(r.returncode, 0)
        self.assertIn("skipped: overlap", r.stdout)
        self.assertEqual(len(remind.read_job_history("nightly")), 2)


class TerminalNameTests(JobEnv):
    def test_alt_name_when_primary_live(self):
        write_job(self.tmp, "nightly")
        now = dt.datetime.now()
        primary = f"job-nightly-{now.strftime('%Y%m%d')}"
        self.fake_hc_state.write_text(json.dumps({
            "terminals": {
                "t-old": {
                    "address": "t-old", "name": primary, "state": "live",
                    "labels": {"remind": "job"}, "status": {"state": "working"},
                    "created_ms": 1,
                }
            }
        }))
        r = self.run_remind("job", "run", "nightly", "--now")
        self.assertEqual(r.returncode, 0, r.stderr)
        alt = f"job-nightly-{now.strftime('%m%d%H%M')}"
        self.assertIn(f"--name {alt}", Path(self.env["FAKE_HC_LOG"]).read_text())


class FinishNotifyTests(JobEnv):
    def _start(self, name: str, run: str, report: Path, notify: str = "on-action") -> None:
        write_job(self.tmp, name, notify=notify)
        report.parent.mkdir(parents=True, exist_ok=True)
        remind.append_job_history(name, {"run": run, "event": "start", "report": str(report)})

    def test_finish_on_action_ok_silent(self):
        run, report = "20261210-120000", self.tmp / "runs" / "nightly" / "2026-12-10.md"
        self._start("nightly", run, report)
        report.write_text("Verdict: OK\nall good\n")
        r = self.run_remind("job", "finish", "nightly", "--run", run)
        self.assertEqual(r.returncode, 0)
        self.assertFalse((self.tmp / "notify.log").exists())

    def test_finish_on_action_needed_notifies(self):
        run, report = "20261210-120001", self.tmp / "runs" / "nightly" / "2026-12-10.md"
        self._start("nightly", run, report)
        report.write_text("Verdict: ACTION NEEDED\noops\n")
        self.run_remind("job", "finish", "nightly", "--run", run)
        notify = self.tmp.joinpath("notify.log").read_text()
        self.assertIn("nightly: ACTION NEEDED", notify)
        self.assertIn(str(report), notify)

    def test_finish_always_notifies_ok(self):
        run, report = "20261210-120002", self.tmp / "runs" / "daily" / "2026-12-10.md"
        self._start("daily", run, report, notify="always")
        report.write_text("Verdict: OK\n\n")
        self.run_remind("job", "finish", "daily", "--run", run)
        self.assertIn("daily: OK", self.tmp.joinpath("notify.log").read_text())

    def test_finish_never_silent_failed(self):
        run, report = "20261210-120003", self.tmp / "runs" / "quiet" / "2026-12-10.md"
        self._start("quiet", run, report, notify="never")
        self.run_remind("job", "finish", "quiet", "--run", run)
        self.assertFalse((self.tmp / "notify.log").exists())
        hist = remind.read_job_history("quiet")
        self.assertEqual(hist[-1]["status"], "FAILED")
        self.assertEqual(hist[-1]["detail"], "no report")

    def test_finish_idempotent_no_second_notify(self):
        run, report = "20261210-120004", self.tmp / "runs" / "nightly" / "2026-12-10.md"
        self._start("nightly", run, report)
        report.write_text("Verdict: ACTION NEEDED\nx\n")
        self.run_remind("job", "finish", "nightly", "--run", run)
        n1 = self.tmp.joinpath("notify.log").read_text().count("notify-send")
        r2 = self.run_remind("job", "finish", "nightly", "--run", run)
        self.assertIn("already finished", r2.stdout)
        n2 = self.tmp.joinpath("notify.log").read_text().count("notify-send")
        self.assertEqual(n1, n2)


class ReapTests(JobEnv):
    def test_reap_wrong_run_label_refuses(self):
        write_job(self.tmp, "nightly")
        run = "20261210-120000"
        remind.append_job_history("nightly", {
            "run": run, "event": "start", "terminal": "job-nightly-x", "address": "t1",
            "report": str(self.tmp / "runs" / "nightly" / "2026-12-10.md"),
        })
        self.fake_hc_state.write_text(json.dumps({
            "terminals": {
                "t1": {"address": "t1", "name": "job-nightly-x", "state": "live",
                          "labels": {"remind.job": "nightly", "remind.run": "wrong"},
                          "status": {"state": "working"}},
            }
        }))
        r = self.run_remind("job", "reap", "nightly", run, "t1")
        self.assertEqual(r.returncode, 0)
        self.assertIn("terminal mismatch", r.stderr)
        log = Path(self.env["FAKE_HC_LOG"]).read_text()
        self.assertNotIn("interrupt", log)
        self.assertNotIn("kill", log)
        hist = remind.read_job_history("nightly")
        self.assertEqual(hist[-1]["detail"], "reap refused: terminal mismatch")

    def test_reap_wrong_terminal_name_refuses(self):
        write_job(self.tmp, "nightly")
        run = "20261210-120000"
        remind.append_job_history("nightly", {
            "run": run, "event": "start", "terminal": "job-nightly-x", "address": "t1",
            "report": str(self.tmp / "runs" / "nightly" / "2026-12-10.md"),
        })
        self.fake_hc_state.write_text(json.dumps({
            "terminals": {
                "t1": {"address": "t1", "name": "other-name", "state": "live",
                          "labels": {"remind.job": "nightly", "remind.run": run},
                          "status": {"state": "working"}},
            }
        }))
        self.run_remind("job", "reap", "nightly", run, "t1")
        log = Path(self.env["FAKE_HC_LOG"]).read_text()
        self.assertNotIn("kill", log)

    def test_reap_timeout_kills_only_target(self):
        write_job(self.tmp, "nightly")
        run = "20261210-120000"
        remind.append_job_history("nightly", {
            "run": run, "event": "start", "terminal": "job-nightly-x", "address": "t-good",
            "report": str(self.tmp / "runs" / "nightly" / "2026-12-10.md"),
        })
        self.fake_hc_state.write_text(json.dumps({
            "terminals": {
                "t-good": {"address": "t-good", "name": "job-nightly-x", "state": "live",
                             "labels": {"remind.job": "nightly", "remind.run": run},
                             "status": {"state": "working"}},
                "t-other": {"address": "t-other", "name": "other", "state": "live",
                              "labels": {"remind.job": "other"}, "status": {"state": "working"}},
            }
        }))
        r = self.run_remind("job", "reap", "nightly", run, "t-good")
        self.assertEqual(r.returncode, 0)
        log = Path(self.env["FAKE_HC_LOG"]).read_text()
        self.assertIn("interrupt t-good", log)
        self.assertIn("kill t-good", log)
        self.assertNotIn("t-other", log.replace("hc get t-other", ""))
        self.assertNotIn("interrupt t-other", log)
        hist = remind.read_job_history("nightly")
        self.assertIn("timeout after 45m", hist[-1]["detail"])
        self.assertTrue((self.tmp / "notify.log").exists())

    def test_reap_done_terminal_not_killed(self):
        write_job(self.tmp, "nightly")
        run = "20261210-120000"
        remind.append_job_history("nightly", {
            "run": run, "event": "start", "terminal": "job-nightly-x", "address": "t-done",
            "report": str(self.tmp / "runs" / "nightly" / "2026-12-10.md"),
        })
        self.fake_hc_state.write_text(json.dumps({
            "terminals": {
                "t-done": {"address": "t-done", "name": "job-nightly-x", "state": "finished",
                             "labels": {"remind.job": "nightly", "remind.run": run},
                             "status": {"state": "done"}},
            }
        }))
        self.run_remind("job", "reap", "nightly", run, "t-done")
        log = Path(self.env["FAKE_HC_LOG"]).read_text()
        self.assertNotIn("interrupt", log)
        self.assertNotIn("kill", log)

    def test_reap_with_report_records_verdict(self):
        write_job(self.tmp, "nightly")
        run = "20261210-120000"
        report = self.tmp / "runs" / "nightly" / "2026-12-10.md"
        report.parent.mkdir(parents=True)
        report.write_text("Verdict: OK\ndone\n")
        remind.append_job_history("nightly", {
            "run": run, "event": "start", "terminal": "job-nightly-x", "address": "t1",
            "report": str(report),
        })
        self.fake_hc_state.write_text(json.dumps({
            "terminals": {
                "t1": {"address": "t1", "name": "job-nightly-x", "state": "live",
                          "labels": {"remind.job": "nightly", "remind.run": run},
                          "status": {"state": "working"}},
            }
        }))
        self.run_remind("job", "reap", "nightly", run, "t1")
        hist = remind.read_job_history("nightly")
        self.assertEqual(hist[-1]["event"], "end")
        self.assertEqual(hist[-1]["status"], "OK")


class CleanupTests(JobEnv):
    def test_cleanup_only_old_finished_job_terminals(self):
        write_job(self.tmp, "nightly")
        young_ms = int(dt.datetime.now().timestamp() * 1000)
        old_ms = 1
        self.fake_hc_state.write_text(json.dumps({
            "terminals": {
                "t-old-fin": {"address": "t-old-fin", "name": "a", "state": "finished",
                                "labels": {"remind": "job", "remind.job": "nightly"},
                                "status": {"state": "done"}, "created_ms": old_ms},
                "t-old-live": {"address": "t-old-live", "name": "b", "state": "live",
                                 "labels": {"remind": "job", "remind.job": "nightly"},
                                 "status": {"state": "done"}, "created_ms": old_ms},
                "t-work": {"address": "t-work", "name": "c", "state": "live",
                             "labels": {"remind": "job", "remind.job": "nightly"},
                             "status": {"state": "working"}, "created_ms": old_ms},
                "t-young": {"address": "t-young", "name": "d", "state": "finished",
                              "labels": {"remind": "job", "remind.job": "nightly"},
                              "status": {"state": "done"}, "created_ms": young_ms},
                "t-legacy": {"address": "t-legacy", "name": "e", "state": "finished",
                               "labels": {"remind": "job"}, "status": {"state": "done"},
                               "created_ms": old_ms},
            }
        }))
        self.run_remind("job", "run", "nightly", "--now")
        log = Path(self.env["FAKE_HC_LOG"]).read_text()
        self.assertIn("kill t-old-live", log)
        self.assertIn("rm t-old-fin", log)
        self.assertIn("rm t-old-live", log)
        self.assertNotIn("rm t-work", log)
        self.assertNotIn("rm t-young", log)
        self.assertNotIn("rm t-legacy", log)
        self.assertNotIn("kill t-legacy", log)


class DigestTests(JobEnv):
    def test_digest_yesterday_and_notify(self):
        yesterday = (dt.date.today() - dt.timedelta(days=1)).isoformat()
        write_job(self.tmp, "done")
        write_job(self.tmp, "idle")
        remind.append_job_history("done", {
            "ts": f"{yesterday}T08:00:00", "run": "r1", "event": "end", "status": "OK",
        })
        r = self.run_remind("job", "digest")
        self.assertIn(f"Jobs {yesterday}:", r.stdout)
        self.assertIn("done: OK", r.stdout)
        self.assertIn("idle: no run", r.stdout)
        r2 = self.run_remind("job", "digest", "--notify")
        self.assertEqual(r2.returncode, 0)
        self.assertTrue((self.tmp / "notify.log").exists())


class JobLsJsonTests(JobEnv):
    def test_job_ls_json_last_result(self):
        write_job(self.tmp, "nightly")
        remind.append_job_history("nightly", {
            "ts": "2026-12-09T12:00:00", "run": "r1", "event": "end", "status": "OK",
        })
        r = self.run_remind("job", "ls", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = json.loads(r.stdout)
        row = next(x for x in rows if x["name"] == "nightly")
        self.assertIn("OK 2026-12-09", row["last"])


if __name__ == "__main__":
    unittest.main()
