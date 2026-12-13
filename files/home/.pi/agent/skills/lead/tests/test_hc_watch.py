"""Exercise the lead completion watcher against a fake hc event stream; never contact a running terminal."""
import _isolate  # noqa: F401  (first: sets PI_LEAD_TEST and temp state dirs)
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
WATCH = SCRIPTS / 'watch.py'
REPORT_DONE = SCRIPTS / 'report-done.sh'
LIB = SCRIPTS / 'lib.sh'

FAKE_HC = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
root = Path(os.environ['FAKE_HC_DIR'])
cmd = args[0]
if cmd != 'send':
    with (root / 'calls.jsonl').open('a') as f: f.write(json.dumps(args) + '\\n')
if cmd == 'events':
    source = 'lead-events.jsonl' if '--terminal' in args else 'worker-events.jsonl'
    path = root / source
    import time
    for line in (path.read_text().splitlines() if path.exists() else []):
        if line.startswith('{"sleep"'): time.sleep(json.loads(line)['sleep']); continue
        sys.stdout.write(line + '\\n'); sys.stdout.flush()
elif cmd == 'read':
    queue = root / 'screens.json'
    screens = json.loads(queue.read_text()) if queue.exists() else []
    print(screens.pop(0) if screens else '')
    queue.write_text(json.dumps(screens))
elif cmd == 'send':
    import time as _time
    def log_send():
        with (root / 'calls.jsonl').open('a') as f:
            f.write(json.dumps(args) + '\\n')
    flag = root / 'blocked-once'
    if flag.exists():
        flag.unlink()
        log_send()
        sys.stderr.write(json.dumps({'error': {'kind': 'blocked', 'message': 'blocked'}}))
        sys.exit(9)
    attempts = root / 'send_attempts'
    n = int(attempts.read_text()) if attempts.exists() else 0
    attempts.write_text(str(n + 1))
    with (root / 'send_times.jsonl').open('a') as tf:
        tf.write(str(_time.time()) + '\\n')
    if os.environ.get('SEND_GONE'):
        sys.stderr.write(json.dumps({'error': {'kind': 'not_found'}}))
        sys.exit(3)
    fails = int(os.environ.get('SEND_FAILS', '0'))
    if n < fails:
        sys.stderr.write(json.dumps({'error': {'kind': 'transient', 'message': 'fail'}}))
        sys.exit(3)
    log_send()
    print('{}')
else:
    sys.exit(99)
'''


def snapshot(state, address='t3z'):
    return {'channel': None, 'seq': 1, 'terminals': [{'address': address, 'state': 'live', 'status': {'app': 'pi', 'state': state}}]}


def status(state, address='t3z'):
    return {'jsonrpc': '2.0', 'method': 'event', 'params': {'terminal': address, 'type': 'status', 'data': {'status': {'app': 'pi', 'state': state} if state else None}}}


def finished(address='t3z'):
    return {'jsonrpc': '2.0', 'method': 'event', 'params': {'terminal': address, 'type': 'finished', 'data': {'exit_code': 0, 'reason': 'killed'}}}


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='hc-watch-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        hc = bin_dir / 'hc'
        hc.write_text(FAKE_HC)
        hc.chmod(0o700)
        self.wt = self.root / 'wt'
        self.wt.mkdir()
        subprocess.run(['git', 'init', '-q', '-b', 'master', str(self.wt)], check=True)
        self.git('config', 'user.name', 'T')
        self.git('config', 'user.email', 't@example.invalid')
        self.git('commit', '-q', '--allow-empty', '-m', 'base')
        self.git('switch', '-q', '-c', 'worktree/fix')
        self.git('commit', '-q', '--allow-empty', '-m', 'work')
        self.state_dir = self.root / 'state'
        self.state = self.state_dir / 'fix.json'
        self.subagents = self.root / 'subagents'
        self.subagents.mkdir()
        self.write_state(lead='t2h')
        self.env = dict(
            os.environ,
            PATH=str(bin_dir) + os.pathsep + os.environ['PATH'],
            FAKE_HC_DIR=str(self.root),
            WORKTREE_WATCHERS_DIR=str(self.state_dir),
            PI_SUBAGENTS_TMP=str(self.subagents),
        )

    def git(self, *args):
        subprocess.run(['git', '-C', str(self.wt), *args], check=True, capture_output=True, timeout=10)

    def write_state(self, lead):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps({'slug': 'fix', 'terminal': 't3z', 'worktreePath': str(self.wt), 'base': 'master',
                                          'lead': {'terminal': lead, 'cwd': '/x'}}))

    def write_marker(self, sha='abc123', note=''):
        marker_dir = self.state_dir / 'done'
        marker_dir.mkdir(parents=True, exist_ok=True)
        body = json.dumps({'slug': 'fix', 'sha': sha, 'ahead': 1, 'dirty': 0, 'note': note, 'at': '2026-01-01T00:00:00Z'})
        (marker_dir / 'fix.json').write_text(body)
        return body

    def stream(self, name, events):
        (self.root / name).write_text(''.join(json.dumps(e) + '\n' for e in events))

    def run_watch(self, events, settle='0.2', quiet='0.25', ttl='7200', lead_events=None, env=None, timeout=60):
        self.stream('worker-events.jsonl', events)
        if lead_events:
            self.stream('lead-events.jsonl', lead_events)
        return subprocess.run(
            ['python3', str(WATCH), '--slug', 'fix', '--state', str(self.state),
             '--settle', settle, '--quiet', quiet, '--ttl', ttl],
            env=env or self.env, capture_output=True, text=True, timeout=timeout)

    def sends(self):
        path = self.root / 'calls.jsonl'
        calls = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [c for c in calls if c[0] == 'send']

    def test_marker_notifies_once(self):
        self.write_marker('sha-one')
        result = self.run_watch([snapshot('idle'), status('working'), status('done'), {'sleep': 0.7}])
        self.assertEqual(result.returncode, 1, result.stderr)
        sends = self.sends()
        self.assertEqual(len(sends), 1)
        self.assertIn('REPORT READY (marker)', sends[0][2])
        self.assertNotIn('heuristic', sends[0][2])

    def test_unchanged_marker_does_not_repeat(self):
        self.write_marker('same')
        pause = {'sleep': 0.7}
        self.run_watch([snapshot('idle'), status('working'), status('done'), pause,
                        status('working'), status('done'), pause], settle='0.15', quiet='0.2')
        self.assertEqual(len(self.sends()), 1)

    def test_heuristic_idle_once_per_fingerprint(self):
        pause = {'sleep': 0.7}
        self.run_watch([snapshot('idle'), status('working'), status('done'), pause, pause], quiet='0.3')
        self.assertEqual(len(self.sends()), 1)
        self.assertIn('idle, no report (heuristic)', self.sends()[0][2])

    def test_a_finished_turn_uses_heuristic_without_marker(self):
        result = self.run_watch([snapshot('idle'), status('working'), status('done'), {'sleep': 0.7}])
        self.assertEqual(result.returncode, 1, result.stderr)
        sends = self.sends()
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0][:2], ['send', 't2h'])
        self.assertNotIn('--force', sends[0])
        self.assertIn('idle, no report (heuristic)', sends[0][2])
        self.assertIn('hc read --lines 80 t3z', sends[0][2])
        self.assertIn('1 commit(s) ahead of master', sends[0][2])

    def test_marker_change_notifies_again(self):
        self.write_marker('first')
        pause = {'sleep': 0.7}
        self.run_watch([snapshot('idle'), status('working'), status('done'), pause], quiet='0.3')
        self.assertEqual(len(self.sends()), 1)
        (self.root / 'calls.jsonl').unlink(missing_ok=True)
        self.write_marker('second')
        self.run_watch([snapshot('idle'), status('working'), status('done'), pause], quiet='0.3')
        sends = self.sends()
        self.assertEqual(len(sends), 1)
        self.assertIn('REPORT READY (marker)', sends[0][2])

    def test_a_turn_that_resumes_within_the_settle_time_is_one_notice(self):
        self.run_watch([snapshot('idle'), status('working'), status('done'), status('working'), status('done'),
                        {'sleep': 0.7}])
        self.assertEqual(len(self.sends()), 1)

    def helper_output(self, worktree=None, age_sec=0.0):
        """One Pi background subagent task output file (activity.helpers_active reads these)."""
        folder = self.subagents / (worktree or str(self.wt)).strip('/').replace('/', '-')
        tasks = folder / 'sess' / 'tasks'
        tasks.mkdir(parents=True, exist_ok=True)
        path = tasks / 'a.output'
        path.write_text('x')
        if age_sec:
            stamp = time.time() - age_sec
            os.utime(path, (stamp, stamp))
        return path

    def inbox_events(self, kind):
        inbox = self.state_dir / 'inbox' / 'fix.jsonl'
        if not inbox.exists():
            return []
        return [e for e in (json.loads(line) for line in inbox.read_text().splitlines() if line.strip())
                if e.get('kind') == kind]

    def idle_events(self):
        return self.inbox_events('idle')

    def load_watch(self):
        spec = importlib.util.spec_from_file_location('lead_watch_ww', WATCH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_no_done_notice_while_background_agents_still_run(self):
        self.helper_output()
        pause = {'sleep': 0.6}
        result = self.run_watch([snapshot('idle'), status('working'), status('done'), pause,
                                 status('working'), status('done'), {'sleep': 0.7}], settle='0.2')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('background agents still running', result.stderr)
        self.assertEqual(self.idle_events(), [])

    def test_stale_helper_output_still_gets_the_idle_notice(self):
        self.helper_output(age_sec=600)
        pause = {'sleep': 0.7}
        self.run_watch([snapshot('idle'), status('working'), status('done'), pause], settle='0.2')
        self.assertEqual(len(self.idle_events()), 1)

    def test_helper_output_from_another_worktree_does_not_hold_a_notice(self):
        self.helper_output(worktree='/somewhere/else/worker')
        pending = {'sleep': 0.7}
        self.run_watch([snapshot('idle'), status('working'), status('done'), pending], settle='0.2')
        self.assertEqual(len(self.idle_events()), 1)

    def test_idle_heuristic_waits_for_fresh_background_agent_output(self):
        """No done/settle path: the idle timer itself asks the helper check first."""
        output = self.helper_output()
        pause = {'sleep': 0.7}
        fresh = self.run_watch([snapshot('idle'), pause], settle='0.2', quiet='0.25')
        self.assertEqual(fresh.returncode, 1, fresh.stderr)
        self.assertNotIn('background agents still running', fresh.stderr)
        self.assertEqual(self.idle_events(), [])
        stamp = time.time() - 600
        os.utime(output, (stamp, stamp))
        stale = self.run_watch([snapshot('idle'), pause], settle='0.2', quiet='0.25')
        self.assertEqual(stale.returncode, 1, stale.stderr)
        self.assertEqual(len(self.idle_events()), 1)

    def test_worker_that_never_resumes_while_helpers_run_still_gets_its_exit_notice(self):
        self.helper_output()
        result = self.run_watch(
            [snapshot('idle'), status('working'), status('done'), {'sleep': 0.6}, finished()], settle='0.2')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('background agents still running', result.stderr)
        self.assertEqual(self.idle_events(), [])
        self.assertEqual(len(self.inbox_events('exited')), 1)

    def test_worker_worktree_falls_back_to_the_startup_state(self):
        watch_module = self.load_watch()
        self.assertEqual(watch_module.worker_worktree({'worktreePath': '/now'}, '/startup'), '/now')
        self.assertEqual(watch_module.worker_worktree({}, '/startup'), '/startup')
        self.assertEqual(watch_module.worker_worktree({'worktreePath': ''}, '/startup'), '/startup')
        self.assertEqual(watch_module.worker_worktree({}, ''), '')

    def test_two_marker_versions_each_notify_once(self):
        pause = {'sleep': 0.7}
        self.write_marker('turn-1')
        self.run_watch([snapshot('idle'), status('working'), status('done'), pause], settle='0.2', quiet='0.25')
        self.assertEqual(len(self.sends()), 1)
        (self.root / 'calls.jsonl').unlink(missing_ok=True)
        self.write_marker('turn-2')
        self.run_watch([snapshot('idle'), status('working'), status('done'), pause], settle='0.2', quiet='0.25')
        self.assertEqual(len(self.sends()), 1)

    def test_no_notice_for_a_status_that_was_already_there_or_never_worked(self):
        self.run_watch([snapshot('done'), status('done'), status('idle')])
        self.assertEqual(self.sends(), [])

    def test_blocked_worker_is_reported_at_once_and_never_forced(self):
        self.run_watch([snapshot('idle'), status('working'), status('blocked')], settle='30', quiet='30')
        sends = self.sends()
        self.assertEqual(len(sends), 1)
        self.assertIn('blocked', sends[0][2])
        self.assertIn('do not force', sends[0][2])

    def test_blocked_lead_gets_the_notice_once_it_continues(self):
        (self.root / 'blocked-once').write_text('')
        self.write_marker('sha')
        self.run_watch([snapshot('idle'), status('working'), status('done'), {'sleep': 0.5}],
                       lead_events=[snapshot('blocked', 't2h'), status('working', 't2h')])
        sends = self.sends()
        self.assertEqual(len(sends), 2)
        self.assertEqual(sends[0], sends[1])

    def test_worker_exit_is_reported_and_ends_the_watcher(self):
        result = self.run_watch([snapshot('idle'), status('working'), finished()], quiet='30')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.sends()), 1)
        self.assertIn('has exited', self.sends()[0][2])

    def test_gone_worker_or_lead_is_not_an_error_loop(self):
        gone = self.run_watch([{'channel': None, 'seq': 1, 'terminals': []}])
        self.assertEqual((gone.returncode, self.sends()), (0, []))
        pid_file = self.state_dir / 'watch-pid' / 'fix.pid'
        self.assertFalse(pid_file.exists())
        (self.root / 'calls.jsonl').unlink(missing_ok=True)
        result = self.run_watch([snapshot('idle'), status('working'), status('done'), {'sleep': 30}],
                                env=dict(self.env, SEND_GONE='1'), ttl='7200', quiet='0.2', timeout=90)
        self.assertIn('giving up heuristic', result.stderr)
        self.assertEqual(self.sends(), [])

    def test_no_lead_recorded_sends_nothing(self):
        self.write_state(lead='')
        result = self.run_watch([snapshot('idle'), status('working'), status('done'), {'sleep': 0.8}],
                                quiet='0.2')
        self.assertIn('no lead terminal', result.stderr)
        self.assertEqual(self.sends(), [])

    def test_only_this_workers_events_count(self):
        self.run_watch([snapshot('idle'), status('working'), status('done', 't99')], settle='0', quiet='0.5')
        self.assertEqual(self.sends(), [])

    def test_report_done_script_writes_marker(self):
        env = dict(self.env)
        r = subprocess.run(['bash', str(REPORT_DONE), '--slug', 'fix', '--note', 'done'], env=env,
                           capture_output=True, text=True, timeout=10)
        self.assertEqual(r.returncode, 0, r.stderr)
        marker = self.state_dir / 'done' / 'fix.json'
        self.assertTrue(marker.is_file())
        data = json.loads(marker.read_text())
        self.assertEqual(data['slug'], 'fix')
        self.assertEqual(data['note'], 'done')

    def run_lib(self, snippet, env=None):
        return subprocess.run(
            ['bash', '-c', f'source "{LIB}"\n{snippet}'],
            env=env or self.env, capture_output=True, text=True, timeout=10)

    def test_failed_send_retries_then_succeeds(self):
        (self.root / 'screens.json').write_text(json.dumps([''] * 30))
        env = dict(self.env, SEND_FAILS='2')
        t0 = time.time()
        self.run_watch([snapshot('idle'), status('working'), status('done'), {'sleep': 8}],
                       quiet='0.2', env=env, timeout=30)
        attempts = int((self.root / 'send_attempts').read_text())
        self.assertEqual(attempts, 3)
        heuristic = [c for c in self.sends() if 'heuristic' in c[2]]
        self.assertEqual(len(heuristic), 1)
        times = [float(line) for line in (self.root / 'send_times.jsonl').read_text().splitlines()]
        self.assertEqual(len(times), 3)
        self.assertGreaterEqual(times[1] - times[0], 0.45)
        self.assertGreaterEqual(times[2] - times[1], 0.9)
        self.assertGreaterEqual(times[-1] - t0, 1.3)

    def test_permanent_send_failure_stops_after_cap(self):
        (self.root / 'screens.json').write_text(json.dumps([''] * 30))
        env = dict(self.env, SEND_FAILS='99')
        result = self.run_watch([snapshot('idle'), status('working'), status('done'), {'sleep': 20}],
                                quiet='0.2', env=env, timeout=90)
        self.assertIn('giving up heuristic', result.stderr)
        self.assertEqual(int((self.root / 'send_attempts').read_text()), 5)
        self.assertEqual(self.sends(), [])

    def test_marker_notice_while_worker_still_working(self):
        self.write_marker('during-work')
        self.run_watch([snapshot('working'), status('working'), {'sleep': 0.4}, status('done'), {'sleep': 0.3}],
                       quiet='30')
        sends = self.sends()
        self.assertEqual(len(sends), 1)
        self.assertIn('REPORT READY (marker)', sends[0][2])

    def test_ttl_exit_removes_pid_file(self):
        result = self.run_watch(
            [snapshot('idle'), status('working'), {'sleep': 1.2}, {'sleep': 1.2}, status('done')],
            quiet='30', ttl='1', settle='30')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('no state change', result.stderr)
        self.assertFalse((self.state_dir / 'watch-pid' / 'fix.pid').exists())

    def test_changed_git_fingerprint_produces_second_heuristic_notice(self):
        pause = {'sleep': 0.7}
        self.run_watch([snapshot('idle'), status('working'), status('done'), pause], quiet='0.25')
        self.assertEqual(len(self.sends()), 1)
        self.git('commit', '-q', '--allow-empty', '-m', 'more')
        (self.root / 'calls.jsonl').unlink(missing_ok=True)
        (self.root / 'send_attempts').unlink(missing_ok=True)
        self.run_watch([snapshot('idle'), status('working'), status('done'), pause], quiet='0.25')
        sends = self.sends()
        self.assertEqual(len(sends), 1)
        self.assertIn('heuristic', sends[0][2])

    def test_malformed_and_symlinked_pid_files_rejected(self):
        pf = self.state_dir / 'watch-pid' / 'fix.pid'
        pf.parent.mkdir(parents=True, exist_ok=True)
        pf.write_text('abc\n')
        self.assertNotEqual(self.run_lib('read_watcher_pid_file fix || exit 1').returncode, 0)
        pf.write_text('12345x\n')
        self.assertNotEqual(self.run_lib('read_watcher_pid_file fix || exit 1').returncode, 0)
        pf.write_text('')
        self.assertNotEqual(self.run_lib('read_watcher_pid_file fix || exit 1').returncode, 0)
        pf.write_text('12\n34\n56\n')
        self.assertNotEqual(self.run_lib('read_watcher_pid_file fix || exit 1').returncode, 0)
        pf.unlink()
        target = self.root / 'real.pid'
        target.write_text('99999\n1\n')
        pf.symlink_to(target)
        out = self.run_lib('read_watcher_pid_file fix || echo rejected')
        self.assertIn('rejected', out.stdout)

    def test_watch_py_argv_exactness_and_pid_starttime(self):
        self.stream('worker-events.jsonl', [snapshot('idle'), finished()])
        proc = subprocess.Popen(
            ['python3', str(WATCH), '--slug', 'fix', '--state', str(self.state),
             '--settle', '30', '--quiet', '30', '--ttl', '7200'],
            env=self.env)
        pf = self.state_dir / 'watch-pid' / 'fix.pid'
        for _ in range(50):
            if pf.is_file():
                break
            time.sleep(0.05)
        self.assertTrue(pf.is_file())
        lines = pf.read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0], str(proc.pid))
        ok = self.run_lib(f'watch_py_cmdline_ok {proc.pid} fix && echo yes || echo no')
        self.assertIn('yes', ok.stdout)
        wrong = self.run_lib(f'watch_py_cmdline_ok {proc.pid} other-slug && echo yes || echo no')
        self.assertIn('no', wrong.stdout)
        wrapped = subprocess.Popen(['bash', '-c', 'sleep 30'], env=self.env)
        self.addCleanup(wrapped.terminate)
        bash_cmd = self.run_lib(f'watch_py_cmdline_ok {wrapped.pid} fix && echo yes || echo no')
        self.assertIn('no', bash_cmd.stdout)
        wrapped.terminate()
        wrapped.wait(timeout=5)
        self.assertEqual(proc.wait(timeout=15), 0)
        self.assertFalse(pf.exists())

    def test_pid_starttime_mismatch_rejected(self):
        sleeper = subprocess.Popen(['sleep', '20'])
        self.addCleanup(sleeper.kill)
        pf = self.state_dir / 'watch-pid' / 'fix.pid'
        pf.parent.mkdir(parents=True, exist_ok=True)
        pf.write_text(f'{sleeper.pid}\n0\n')
        out = self.run_lib('read_watcher_pid_file fix || echo rejected')
        self.assertIn('rejected', out.stdout)
        cmd = self.run_lib(f'watch_py_cmdline_ok {sleeper.pid} fix && echo yes || echo no')
        self.assertIn('no', cmd.stdout)

    def test_watch_gc_kills_only_by_pid_not_hc_name(self):
        self.stream('worker-events.jsonl', [{'sleep': 8}])
        proc = subprocess.Popen(
            ['python3', str(WATCH), '--slug', 'fix', '--state', str(self.state),
             '--settle', '30', '--quiet', '30', '--ttl', '7200'],
            env=self.env)
        self.addCleanup(proc.terminate)
        pf = self.state_dir / 'watch-pid' / 'fix.pid'
        for _ in range(50):
            if pf.is_file():
                break
            time.sleep(0.05)
        (self.root / 'calls.jsonl').unlink(missing_ok=True)
        gc = subprocess.run(['bash', str(SCRIPTS / 'watch-gc.sh'), '--kill'],
                            env=dict(self.env, LEAD_WATCH_TTL_SEC='0'), capture_output=True, text=True, timeout=10)
        self.assertEqual(gc.returncode, 0, gc.stderr)
        proc.wait(timeout=5)
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(pf.exists())
        calls = [json.loads(line) for line in (self.root / 'calls.jsonl').read_text().splitlines()] if (self.root / 'calls.jsonl').exists() else []
        self.assertFalse(any(c[0] in ('kill', 'rm') for c in calls))

    def test_watch_gc_skips_state_lookup_for_invalid_slug(self):
        pid_dir = self.state_dir / 'watch-pid'
        pid_dir.mkdir(parents=True, exist_ok=True)
        trap = self.state_dir.parent / 'gc-trap.json'
        trap.write_text('{}')
        (pid_dir / 'x..-slash.pid').write_text('99999\n1\n')
        gc = subprocess.run(['bash', str(SCRIPTS / 'watch-gc.sh')],
                            env=self.env, capture_output=True, text=True, timeout=10)
        self.assertEqual(gc.returncode, 0, gc.stderr)
        self.assertIn('invalid-slug', gc.stdout)
        self.assertIn('x..-slash', gc.stdout)
        self.assertEqual(trap.read_text(), '{}')


if __name__ == '__main__':
    unittest.main()
