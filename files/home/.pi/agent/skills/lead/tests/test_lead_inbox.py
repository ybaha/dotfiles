"""Tests for the lead inbox, digest, stall watchdog and status.sh --inbox.

Run: cd tests && timeout 120 python3 -m unittest -v
Uses a fake `hc` (tests/bin/hc) and a temp state dir; never touches real terminals.
"""
import importlib.util
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / 'scripts'
LEAD = 't1'


def load_watch():
    spec = importlib.util.spec_from_file_location('lead_watch', SCRIPTS / 'watch.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'state'
        self.root.mkdir()
        self.fake = Path(self.tmp.name) / 'fake'
        self.fake.mkdir()
        self.env = dict(os.environ, FAKE_HC_DIR=str(self.fake), WORKTREE_WATCHERS_DIR=str(self.root),
                        HC_TERMINAL_ID=LEAD, PATH=f'{HERE / "bin"}:{os.environ["PATH"]}')
        patcher = unittest.mock.patch.dict(os.environ, self.env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.watch = load_watch()
        self.terms = {LEAD: {'name': 'lead', 'status': 'idle'}}
        self.events = []
        self.flush()

    def flush(self):
        (self.fake / 'state.json').write_text(json.dumps({'terminals': self.terms, 'events': self.events}))

    def worker(self, slug, addr, status='idle', wt=None, wake=False, repo=None):
        self.terms[addr] = {'name': slug, 'status': status, 'status_ms': 0}
        reg = {
            'slug': slug, 'terminal': addr, 'worktreePath': str(wt) if wt else None,
            'lead': {'terminal': LEAD, 'cwd': '/x'},
        }
        if repo is not None:
            reg['repoRoot'] = repo
        if wake:
            reg['wake'] = True
        (self.root / f'{slug}.json').write_text(json.dumps(reg))
        self.flush()

    def sends(self):
        path = self.fake / 'sends.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def inbox(self, slug):
        return self.watch.read_inbox(self.root, slug)

    def run_script(self, name, *args):
        return subprocess.run([str(SCRIPTS / name), *args], capture_output=True, text=True,
                              env=self.env, timeout=60)



class ImmediateTests(Base):
    def test_blocked_sends_single_line_and_records(self):
        self.worker('w1', 't2', status='working', wake=True)
        self.events = [
            {'terminals': [{'address': 't2', 'state': 'live', 'status': {'state': 'working'}}]},
            {'params': {'terminal': 't2', 'type': 'status', 'data': {'status': {'state': 'blocked'}}}},
        ]
        self.flush()
        proc = subprocess.run(
            ['python3', str(SCRIPTS / 'watch.py'), '--slug', 'w1', '--state', str(self.root / 'w1.json'), '--ttl', '30'],
            capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(self.sends(), [{'to': LEAD, 'text': '[lead-watch] w1 NEEDS YOU: blocked'}], proc.stderr)
        self.assertEqual([e['kind'] for e in self.inbox('w1')], ['blocked'])


class DigestTests(Base):
    def add_done(self, slug, addr, status='done'):
        self.worker(slug, addr, status=status)
        self.watch.inbox_append(self.root, slug, 'done', 'report ready')

    def test_two_done_one_batched_digest_after_debounce(self):
        self.add_done('a', 't2')
        self.add_done('b', 't3')
        now = time.time()
        self.assertFalse(self.watch.digest_tick(self.root, LEAD, now=now))          # debounce starts
        self.assertFalse(self.watch.digest_tick(self.root, LEAD, now=now + 10))     # still debouncing
        self.assertTrue(self.watch.digest_tick(self.root, LEAD, now=now + 31))
        self.assertFalse(self.watch.digest_tick(self.root, LEAD, now=now + 100))    # nothing new
        sends = self.sends()
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0]['text'],
                         '[lead-inbox] 2 reports ready (a, b). Run: status.sh --inbox')

    def test_digest_mentions_stalled(self):
        self.add_done('a', 't2')
        self.watch.inbox_append(self.root, 'a', 'stall', 'x')
        self.worker('d', 't4')
        self.watch.inbox_append(self.root, 'd', 'stall', 'x')
        now = time.time()
        self.watch.digest_tick(self.root, LEAD, now=now)
        self.assertTrue(self.watch.digest_tick(self.root, LEAD, now=now + 31))
        self.assertEqual(self.sends()[0]['text'],
                         '[lead-inbox] 1 report ready (a); 2 stalled (a, d). Run: status.sh --inbox')

    def test_held_while_lead_working(self):
        self.add_done('a', 't2')
        self.terms[LEAD]['status'] = 'working'
        self.flush()
        now = time.time()
        for offset in (0, 31, 5000):
            self.assertFalse(self.watch.digest_tick(self.root, LEAD, now=now + offset))
        self.assertEqual(self.sends(), [])
        self.terms[LEAD]['status'] = 'idle'
        self.flush()
        self.assertTrue(self.watch.digest_tick(self.root, LEAD, now=now + 5001))   # long past debounce/gap
        self.assertEqual(len(self.sends()), 1)

    def test_held_while_a_worker_works_until_gap(self):
        self.add_done('a', 't2')
        self.worker('b', 't3', status='working')
        now = time.time()
        self.assertFalse(self.watch.digest_tick(self.root, LEAD, now=now))
        self.assertFalse(self.watch.digest_tick(self.root, LEAD, now=now + 600))
        self.assertTrue(self.watch.digest_tick(self.root, LEAD, now=now + 901))
        self.assertEqual(len(self.sends()), 1)

    def test_settled_resets_when_worker_resumes(self):
        self.add_done('a', 't2')
        now = time.time()
        self.watch.digest_tick(self.root, LEAD, now=now)
        self.terms['t2']['status'] = 'working'
        self.flush()
        self.assertFalse(self.watch.digest_tick(self.root, LEAD, now=now + 20))
        self.terms['t2']['status'] = 'done'
        self.flush()
        self.assertFalse(self.watch.digest_tick(self.root, LEAD, now=now + 40))    # debounce restarted
        self.assertTrue(self.watch.digest_tick(self.root, LEAD, now=now + 75))

    def test_two_watchers_send_one_digest(self):
        self.add_done('a', 't2')
        now = time.time()
        self.watch.digest_tick(self.root, LEAD, now=now)    # start debounce
        self.env['FAKE_HC_SEND_SLEEP'] = '0.6'
        results = []
        with unittest.mock.patch.dict(os.environ, {'FAKE_HC_SEND_SLEEP': '0.6'}):
            threads = [threading.Thread(target=lambda: results.append(
                self.watch.digest_tick(self.root, LEAD, now=now + 60))) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(len(self.sends()), 1)

    def test_already_seen_events_not_digested(self):
        self.add_done('a', 't2')
        self.assertIn('done', self.run_script('status.sh', '--inbox').stdout)
        now = time.time()
        self.watch.digest_tick(self.root, LEAD, now=now)
        self.assertFalse(self.watch.digest_tick(self.root, LEAD, now=now + 60))
        self.assertEqual(self.sends(), [])


class StallTests(Base):
    def make_repo(self, age_min):
        repo = Path(self.tmp.name) / 'repo'
        repo.mkdir()
        old = int(time.time()) - age_min * 60
        env = dict(self.env, GIT_AUTHOR_DATE=f'{old} +0000', GIT_COMMITTER_DATE=f'{old} +0000',
                   GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@t')
        for cmd in (['init', '-q'], ['add', '-A']):
            subprocess.run(['git', '-C', str(repo), *cmd], check=True, env=env)
        (repo / 'f.txt').write_text('x')
        subprocess.run(['git', '-C', str(repo), 'add', '-A'], check=True, env=env)
        subprocess.run(['git', '-C', str(repo), 'commit', '-qm', 'c'], check=True, env=env)
        (repo / 'f.txt').write_text('dirty')
        os.utime(repo / 'f.txt', (old, old))
        return repo

    def setup_worker(self, status, status_age_min=120):
        repo = self.make_repo(120)
        self.worker('w1', 't2', status=status, wt=repo)
        self.terms['t2']['status_ms'] = int((time.time() - status_age_min * 60) * 1000)
        self.flush()
        return json.loads((self.root / 'w1.json').read_text())

    def test_idle_stalled_nudged_once(self):
        state = self.setup_worker('idle')
        tracker = self.watch.StallTracker()
        for _ in range(3):
            self.watch.stall_tick(self.root, state, 't2', tracker)
        self.assertEqual([e['kind'] for e in self.inbox('w1')], ['stall', 'nudged'])
        sends = self.sends()
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0]['to'], 't2')
        self.assertIn('You look stalled', sends[0]['text'])

    def test_never_nudges_blocked(self):
        state = self.setup_worker('blocked')
        self.assertFalse(self.watch.stall_tick(self.root, state, 't2', self.watch.StallTracker()))
        self.assertEqual(self.sends(), [])
        self.assertEqual(self.inbox('w1'), [])

    def test_working_records_stall_without_nudge_then_nudges_once_idle(self):
        state = self.setup_worker('working')
        tracker = self.watch.StallTracker()
        self.watch.stall_tick(self.root, state, 't2', tracker)
        self.watch.stall_tick(self.root, state, 't2', tracker)
        self.assertEqual([e['kind'] for e in self.inbox('w1')], ['stall'])
        self.assertEqual(self.sends(), [])
        self.terms['t2']['status'] = 'done'
        self.flush()
        self.watch.stall_tick(self.root, state, 't2', tracker)
        self.watch.stall_tick(self.root, state, 't2', tracker)
        self.assertEqual([e['kind'] for e in self.inbox('w1')], ['stall', 'nudged'])
        self.assertEqual(len(self.sends()), 1)

    def test_fresh_activity_is_not_a_stall(self):
        state = self.setup_worker('working', status_age_min=1)
        self.assertFalse(self.watch.stall_tick(self.root, state, 't2', self.watch.StallTracker()))
        self.assertEqual(self.inbox('w1'), [])

    def test_clean_idle_with_marker_is_not_a_stall(self):
        state = self.setup_worker('idle')
        (self.root / 'done').mkdir()
        (self.root / 'done' / 'w1.json').write_text('{}')
        self.assertFalse(self.watch.stall_tick(self.root, state, 't2', self.watch.StallTracker()))
        self.assertEqual(self.sends(), [])


class CliTests(Base):
    def test_inbox_empty(self):
        self.assertEqual(self.run_script('status.sh', '--inbox').stdout.strip(), 'no new events')
        self.worker('a', 't2')
        self.assertEqual(self.run_script('status.sh', '--inbox').stdout.strip(), 'no new events')

    def test_cursor_and_peek(self):
        self.worker('a', 't2')
        self.watch.inbox_append(self.root, 'a', 'done', 'first', 'abcdef123')
        peek = self.run_script('status.sh', '--inbox', '--peek').stdout
        self.assertIn('first (abcdef1)', peek)
        again = self.run_script('status.sh', '--inbox').stdout
        self.assertIn('first', again)
        self.assertEqual(self.run_script('status.sh', '--inbox').stdout.strip(), 'no new events')
        self.watch.inbox_append(self.root, 'a', 'stall', 'second')
        out = self.run_script('status.sh', '--inbox').stdout
        self.assertIn('second', out)
        self.assertNotIn('first', out)

    def test_other_leads_events_not_shown(self):
        self.worker('a', 't2')
        state = json.loads((self.root / 'a.json').read_text())
        state['lead']['terminal'] = 't99'
        (self.root / 'a.json').write_text(json.dumps(state))
        self.watch.inbox_append(self.root, 'a', 'done', 'x')
        self.assertEqual(self.run_script('status.sh', '--inbox').stdout.strip(), 'no new events')

    def test_report_done_appends_inbox_event_and_marker(self):
        repo = Path(self.tmp.name) / 'r'
        repo.mkdir()
        subprocess.run(['git', '-C', str(repo), 'init', '-q'], check=True)
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@t',
                        'commit', '-q', '--allow-empty', '-m', 'c'], check=True)
        self.worker('a', 't2', wt=repo)
        proc = self.run_script('report-done.sh', '--slug', 'a', '--note', 'all good')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((self.root / 'done' / 'a.json').is_file())
        events = self.inbox('a')
        self.assertEqual([e['kind'] for e in events], ['done'])
        self.assertIn('all good', events[0]['msg'])
        self.assertEqual(len(events[0]['sha']), 40)

    def test_wake_enabled_and_lead_of_missing_state(self):
        missing = self.root / 'gone.json'
        self.assertFalse(self.watch.wake_enabled(missing))
        state, lead = self.watch.lead_of(missing)
        self.assertEqual(state, {})
        self.assertEqual(lead, '')

    def test_wake_enabled_and_lead_of_invalid_json(self):
        bad = self.root / 'bad.json'
        bad.write_text('{')
        self.assertFalse(self.watch.wake_enabled(bad))
        state, lead = self.watch.lead_of(bad)
        self.assertEqual(state, {})
        self.assertEqual(lead, '')

    def test_clean_slug_state_only_touches_that_slug(self):
        for slug in ('a', 'b'):
            self.watch.inbox_append(self.root, slug, 'done', 'x')
            (self.root / 'status').mkdir(exist_ok=True)
            (self.root / 'status' / f'{slug}.json').write_text('{}')
        (self.root / 'inbox-seen').mkdir()
        (self.root / 'inbox-seen' / 't1.json').write_text('{"a":1,"b":1}')
        subprocess.run(['bash', '-c', f'source {SCRIPTS}/lib.sh; clean_slug_state a'], check=True, env=self.env)
        self.assertFalse((self.root / 'inbox' / 'a.jsonl').exists())
        self.assertFalse((self.root / 'status' / 'a.json').exists())
        self.assertTrue((self.root / 'inbox' / 'b.jsonl').exists())
        self.assertEqual(json.loads((self.root / 'inbox-seen' / 't1.json').read_text()), {'b': 1})

    def test_clean_slug_state_removes_notified(self):
        (self.root / 'notified').mkdir(exist_ok=True)
        (self.root / 'notified' / 'a.json').write_text('{}')
        (self.root / 'notified' / 'b.json').write_text('{}')
        subprocess.run(['bash', '-c', f'source {SCRIPTS}/lib.sh; clean_slug_state a'], check=True, env=self.env)
        self.assertFalse((self.root / 'notified' / 'a.json').exists())
        self.assertTrue((self.root / 'notified' / 'b.json').exists())


if __name__ == '__main__':
    unittest.main()
