"""Exercise the lead completion watcher against a fake hc event stream; never contact a running terminal."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
WATCH = ROOT / 'files/home/.pi/agent/skills/lead/scripts/watch.py'

FAKE_HC = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
root = Path(os.environ['FAKE_HC_DIR'])
with (root / 'calls.jsonl').open('a') as f: f.write(json.dumps(args) + '\\n')
cmd = args[0]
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
    flag = root / 'blocked-once'
    if flag.exists():
        flag.unlink()
        sys.stderr.write(json.dumps({'error': {'kind': 'blocked', 'message': 'blocked'}}))
        sys.exit(9)
    if os.environ.get('SEND_GONE'):
        sys.stderr.write(json.dumps({'error': {'kind': 'not_found'}}))
        sys.exit(3)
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
        self.state = self.root / 'fix.json'
        self.write_state(lead='t2h')
        self.env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ['PATH'], FAKE_HC_DIR=str(self.root))

    def git(self, *args):
        subprocess.run(['git', '-C', str(self.wt), *args], check=True, capture_output=True, timeout=10)

    def write_state(self, lead):
        self.state.write_text(json.dumps({'slug': 'fix', 'terminal': 't3z', 'worktreePath': str(self.wt), 'base': 'master',
                                          'lead': {'terminal': lead, 'cwd': '/x'}}))

    def stream(self, name, events):
        (self.root / name).write_text(''.join(json.dumps(e) + '\n' for e in events))

    def run_watch(self, events, settle='0.3', lead_events=None, env=None):
        self.stream('worker-events.jsonl', events)
        if lead_events:
            self.stream('lead-events.jsonl', lead_events)
        return subprocess.run(['python3', str(WATCH), '--slug', 'fix', '--state', str(self.state), '--settle', settle],
                              env=env or self.env, capture_output=True, text=True, timeout=30)

    def sends(self):
        path = self.root / 'calls.jsonl'
        calls = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [c for c in calls if c[0] == 'send']

    def test_a_finished_turn_tells_the_lead_once_without_forcing(self):
        result = self.run_watch([snapshot('idle'), status('working'), status('done')])
        self.assertEqual(result.returncode, 1, result.stderr)  # the fake stream just ends
        sends = self.sends()
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0][:2], ['send', 't2h'])
        self.assertNotIn('--force', sends[0])
        self.assertIn('worker fix (t3z) is done', sends[0][2])
        self.assertIn('hc read --lines 80 t3z', sends[0][2])
        self.assertIn('1 commit(s) ahead of master', sends[0][2])
        self.assertNotIn('\n', sends[0][2])

    def test_a_turn_that_resumes_within_the_settle_time_is_one_notice(self):
        self.run_watch([snapshot('idle'), status('working'), status('done'), status('working'), status('done'), status('idle')])
        self.assertEqual(len(self.sends()), 1)

    def test_no_done_notice_while_background_agents_still_run(self):
        busy = '● Agents\n└─ ⠏ worker-sol (twin) task\n──────\nClaude / sonnet · medium   Ctx 3%\nUsage  Codex 95%\n2 running agents\n[hc] incomplete'
        (self.root / 'screens.json').write_text(json.dumps([busy]))
        pause = {'sleep': 0.6}
        # turn 1 ends with agents running: silent; it resumes and its next done (screen clear) is announced
        self.run_watch([snapshot('idle'), status('working'), status('done'), pause, status('working'), status('done')], settle='0.2')
        sends = self.sends()
        self.assertEqual(len(sends), 1)
        self.assertNotIn('running agent', sends[0][2])

    def test_one_running_agent_counts_and_a_worker_that_never_resumes_still_gets_its_exit_notice(self):
        (self.root / 'screens.json').write_text(json.dumps(['1 running agent']))
        self.run_watch([snapshot('idle'), status('working'), status('done'), {'sleep': 0.6}, finished()], settle='0.2')
        sends = self.sends()
        self.assertEqual(len(sends), 1)
        self.assertIn('has exited', sends[0][2])

    def test_agent_words_elsewhere_on_the_screen_do_not_hold_a_notice(self):
        (self.root / 'screens.json').write_text(json.dumps(['I will run 2 running agents tests\nthe footer\n0 running agents']))
        self.run_watch([snapshot('idle'), status('working'), status('done')])
        self.assertEqual(len(self.sends()), 1)

    def test_each_turn_gets_its_own_single_notice(self):
        pause = {'sleep': 0.6}
        self.run_watch([snapshot('idle'), status('working'), status('done'), pause, status('working'), status('done')], settle='0.2')
        self.assertEqual(len(self.sends()), 2)

    def test_no_notice_for_a_status_that_was_already_there_or_never_worked(self):
        self.run_watch([snapshot('done'), status('done'), status('idle')])
        self.assertEqual(self.sends(), [])

    def test_blocked_worker_is_reported_at_once_and_never_forced(self):
        self.run_watch([snapshot('idle'), status('working'), status('blocked')], settle='30')
        sends = self.sends()
        self.assertEqual(len(sends), 1)
        self.assertIn('blocked', sends[0][2])
        self.assertIn('do not force', sends[0][2])
        self.assertNotIn('--force', sends[0])

    def test_blocked_lead_gets_the_notice_once_it_continues(self):
        (self.root / 'blocked-once').write_text('')
        self.run_watch([snapshot('idle'), status('working'), status('done')], lead_events=[snapshot('blocked', 't2h'), status('working', 't2h')])
        sends = self.sends()
        self.assertEqual(len(sends), 2)
        self.assertEqual(sends[0], sends[1])
        self.assertNotIn('--force', sends[1])

    def test_worker_exit_is_reported_and_ends_the_watcher(self):
        result = self.run_watch([snapshot('idle'), status('working'), finished()])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.sends()), 1)
        self.assertIn('has exited', self.sends()[0][2])

    def test_gone_worker_or_lead_is_not_an_error_loop(self):
        gone = self.run_watch([{'channel': None, 'seq': 1, 'terminals': []}])
        self.assertEqual((gone.returncode, self.sends()), (0, []))
        result = self.run_watch([snapshot('idle'), status('working'), status('done')], env=dict(self.env, SEND_GONE='1'))
        self.assertIn('could not tell t2h', result.stderr)
        self.assertEqual(len(self.sends()), 1)

    def test_no_lead_recorded_sends_nothing(self):
        self.write_state(lead='')
        result = self.run_watch([snapshot('idle'), status('working'), status('done')])
        self.assertIn('no lead terminal', result.stderr)
        self.assertEqual(self.sends(), [])

    def test_only_this_workers_events_count(self):
        self.run_watch([snapshot('idle'), status('working'), status('done', 't99')], settle='0')
        self.assertEqual(self.sends(), [])


if __name__ == '__main__':
    unittest.main()
