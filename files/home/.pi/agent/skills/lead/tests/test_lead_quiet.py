"""Quiet-by-default lead watcher: inbox + remind notify, no hc send to lead."""
import _isolate  # noqa: F401  (first: sets PI_LEAD_TEST and temp state dirs)
import json
import os
import subprocess
import time
import unittest
from pathlib import Path

from test_lead_inbox import LEAD, SCRIPTS, Base, load_watch

FAKE_NOTIFY = Path(__file__).resolve().parent / 'bin' / 'fake-remind-notify'


class QuietTests(Base):
    def setUp(self):
        super().setUp()
        self.notify_log = self.fake / 'notify.jsonl'
        self.env['LEAD_NOTIFY_CMD'] = f'{FAKE_NOTIFY} notify'
        self.env['LEAD_NOTIFY_GAP_SEC'] = '1800'
        self.env['FAKE_NOTIFY_LOG'] = str(self.notify_log)

    def notifies(self):
        if not self.notify_log.exists():
            return []
        return [json.loads(line) for line in self.notify_log.read_text().splitlines()]

    def run_watch(self, slug, events, quiet='0.3', ttl='60'):
        self.events = events
        self.flush()
        return subprocess.run(
            ['python3', str(SCRIPTS / 'watch.py'), '--slug', slug, '--state',
             str(self.root / f'{slug}.json'), '--quiet', quiet, '--ttl', ttl],
            capture_output=True, text=True, env=self.env, timeout=60)

    def test_blocked_records_inbox_no_hc_send_one_notify(self):
        self.worker('w1', 't2', status='working', repo='/path/to/myrepo')
        proc = self.run_watch('w1', [
            {'terminals': [{'address': 't2', 'state': 'live', 'status': {'state': 'working'}}]},
            {'params': {'terminal': 't2', 'type': 'status', 'data': {'status': {'state': 'blocked'}}}},
        ], quiet='30', ttl='30')
        self.assertIn(proc.returncode, (0, 1), proc.stderr)
        self.assertEqual(self.sends(), [])
        self.assertEqual([e['kind'] for e in self.inbox('w1')], ['stalled'])
        notes = self.notifies()
        self.assertEqual(len(notes), 1)
        text = ' '.join(notes[0][1:]) if len(notes[0]) > 1 else notes[0][0]
        self.assertIn('w1 is blocked', text)
        self.assertIn('myrepo', text)

    def test_second_blocked_within_gap_suppressed(self):
        self.worker('w1', 't2', status='working')
        self.run_watch('w1', [
            {'terminals': [{'address': 't2', 'state': 'live', 'status': {'state': 'blocked'}}]},
        ], quiet='30', ttl='30')
        self.assertEqual(len(self.notifies()), 1)
        (self.root / 'notified' / 'w1.json').write_text(
            json.dumps({'ts': int(time.time()), 'kind': 'blocked'}))
        self.events = [
            {'params': {'terminal': 't2', 'type': 'status', 'data': {'status': {'state': 'working'}}}},
            {'params': {'terminal': 't2', 'type': 'status', 'data': {'status': {'state': 'error'}}}},
        ]
        self.flush()
        subprocess.run(
            ['python3', str(SCRIPTS / 'watch.py'), '--slug', 'w1', '--state',
             str(self.root / 'w1.json'), '--quiet', '30', '--ttl', '30'],
            capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(len(self.notifies()), 1)
        self.assertEqual([e['kind'] for e in self.inbox('w1')], ['stalled', 'failed'])

    def test_notify_after_zero_gap(self):
        self.env['LEAD_NOTIFY_GAP_SEC'] = '0'
        self.worker('w1', 't2', status='working')
        self.run_watch('w1', [
            {'terminals': [{'address': 't2', 'state': 'live', 'status': {'state': 'working'}}]},
            {'params': {'terminal': 't2', 'type': 'status', 'data': {'status': {'state': 'blocked'}}}},
            {'params': {'terminal': 't2', 'type': 'status', 'data': {'status': {'state': 'working'}}}},
            {'params': {'terminal': 't2', 'type': 'status', 'data': {'status': {'state': 'error'}}}},
        ], quiet='30', ttl='30')
        self.assertEqual(len(self.notifies()), 2)

    def test_exited_with_done_marker_silent(self):
        self.worker('w1', 't2', status='working')
        (self.root / 'done').mkdir(exist_ok=True)
        (self.root / 'done' / 'w1.json').write_text('{}')
        proc = self.run_watch('w1', [
            {'terminals': [{'address': 't2', 'state': 'live', 'status': {'state': 'working'}}]},
            {'params': {'terminal': 't2', 'type': 'finished', 'data': {}}},
        ], quiet='30', ttl='30')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.inbox('w1'), [])
        self.assertEqual(self.sends(), [])
        self.assertEqual(self.notifies(), [])

    def test_exited_without_marker_notifies(self):
        self.worker('w1', 't2', status='working')
        proc = self.run_watch('w1', [
            {'terminals': [{'address': 't2', 'state': 'live', 'status': {'state': 'working'}}]},
            {'params': {'terminal': 't2', 'type': 'status', 'data': {'status': {'state': 'working'}}}},
            {'params': {'terminal': 't2', 'type': 'finished', 'data': {}}},
        ], quiet='30', ttl='30')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual([e['kind'] for e in self.inbox('w1')], ['exited'])
        self.assertEqual(len(self.notifies()), 1)
        note = self.notifies()[0]
        self.assertIn('exited without a report', note[-1] if len(note) > 1 else note[0])
        self.assertEqual(self.sends(), [])

    def test_exited_after_reported_failed_is_silent(self):
        self.worker('w1', 't2', status='working')
        self.watch.events.submit(self.root, self.watch.events.draft('w1', 'failed', 'gave up', lead=LEAD))
        proc = self.run_watch('w1', [
            {'terminals': [{'address': 't2', 'state': 'live', 'status': {'state': 'working'}}]},
            {'params': {'terminal': 't2', 'type': 'finished', 'data': {}}},
        ], quiet='30', ttl='30')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual([e['kind'] for e in self.inbox('w1')], ['failed'])
        self.assertEqual(self.notifies(), [])

    def test_duplicate_idle_collapses(self):
        repo = Path(self.tmp.name) / 'repo'
        repo.mkdir()
        subprocess.run(['git', '-C', str(repo), 'init', '-q'], check=True)
        self.worker('w1', 't2', status='idle', wt=repo)
        msg = 'idle, no report (heuristic).'
        self.watch.inbox_append(self.root, 'w1', 'idle', msg)
        self.assertTrue(self.watch.skip_duplicate_idle(self.root, 'w1', msg))
        self.assertFalse(self.watch.skip_duplicate_idle(self.root, 'w1', msg + ' different'))

    def test_old_wake_flag_is_ignored(self):
        self.worker('w1', 't2', status='working')
        state = json.loads((self.root / 'w1.json').read_text())
        state['wake'] = True
        (self.root / 'w1.json').write_text(json.dumps(state))
        proc = self.run_watch('w1', [
            {'terminals': [{'address': 't2', 'state': 'live', 'status': {'state': 'working'}}]},
            {'params': {'terminal': 't2', 'type': 'status', 'data': {'status': {'state': 'blocked'}}}},
        ], quiet='30', ttl='30')
        self.assertIn(proc.returncode, (0, 1), proc.stderr)
        self.assertEqual(self.sends(), [])
        self.assertEqual(len(self.notifies()), 1)


if __name__ == '__main__':
    unittest.main()
