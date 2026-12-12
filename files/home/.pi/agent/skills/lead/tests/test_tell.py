"""tell.sh/prompt.sh send only to a worker's Pi chat; watcher labels stay hidden."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TESTS = Path(__file__).resolve().parent
SKILL = TESTS.parent
SCRIPTS = SKILL / 'scripts'
sys.path.insert(0, str(SCRIPTS))
import watch  # noqa: E402  (module: drain_stdin/notice_due)

FAKE_HC = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

root = Path(os.environ['FAKE_HC_DIR'])
terms = root / 'terms'
terms.mkdir(exist_ok=True)
args = sys.argv[1:]
with (root / 'calls.jsonl').open('a') as handle:
    handle.write(json.dumps(args) + '\\n')


def infos():
    return [json.loads(path.read_text()) for path in sorted(terms.glob('*.json'))]


def find(target):
    for info in infos():
        if target in (info.get('address'), info.get('name')):
            return info
    return None


def flag(name):
    return args[args.index(name) + 1]


cmd = args[0] if args else ''
if cmd == 'ls':
    # like the real hc ls: no labels
    print(json.dumps({'terminals': [{k: v for k, v in i.items() if k != 'labels'} for i in infos()]}))
elif cmd == 'get':
    info = find(args[1])
    if not info:
        sys.exit(3)
    print(json.dumps(info))
elif cmd == 'send':
    with (root / 'sends.jsonl').open('a') as handle:
        handle.write(json.dumps({'address': args[1], 'text': args[2]}) + '\\n')
    print('{}')
elif cmd == 'run':
    labels = dict(args[i + 1].split('=', 1) for i, a in enumerate(args) if a == '--label')
    name = flag('--name')
    info = {'address': os.environ.get('FAKE_RUN_ADDRESS', 't9'), 'name': name,
            'cwd': flag('--cwd'), 'labels': labels, 'state': 'live',
            'status': {'app': 'pi', 'state': 'idle'}, 'argv': [args[-1]]}
    (terms / ('run-' + name + '.json')).write_text(json.dumps(info))
    print(json.dumps({'address': info['address']}))
elif cmd in ('kill', 'rm', 'wait'):
    print('{}')
else:
    sys.exit(99)
'''


class TellTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='lead-tell-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / 'fakebin'
        self.bin.mkdir()
        self.hc = self.bin / 'hc'
        self.hc.write_text(FAKE_HC)
        self.hc.chmod(0o700)
        self.terms = self.root / 'terms'
        self.terms.mkdir()
        self.state = self.root / 'state'
        self.wt = self.root / 'worktrees' / 'repo' / 'fix'
        self.wt.mkdir(parents=True)
        self.env = dict(os.environ, PI_LEAD_TEST='1', HOME=str(self.root / 'home'),
                        PATH=str(self.bin) + os.pathsep + os.environ['PATH'],
                        WORKTREE_WATCHERS_DIR=str(self.state),
                        LEDGER_DIR=str(self.root / 'ledger'),
                        LEAD_PLANS_DIR=str(self.root / 'plans'),
                        LEAD_REVIEWS_DIR=str(self.root / 'reviews'),
                        LEAD_LESSONS_DIR=str(self.root / 'lessons'),
                        FAKE_HC_DIR=str(self.root), HC_TERMINAL_ID='t1')
        for key in ('LEAD_WATCH_QUIET_SEC', 'LEAD_WATCH_TTL_SEC', 'FAKE_RUN_ADDRESS'):
            self.env.pop(key, None)
        self.write_state('fix', 't42')

    # --- fixtures ---
    def write_state(self, slug, terminal, lead='t1'):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / f'{slug}.json').write_text(json.dumps({
            'slug': slug, 'terminal': terminal, 'worktreePath': str(self.wt), 'base': 'master',
            'repoRoot': str(self.root / 'repo'), 'space': slug, 'spawnedAt': '2025-01-01T00:00:00Z',
            'lead': {'terminal': lead, 'cwd': str(self.root / 'repo')}, 'group': None, 'next': False}))

    def term(self, name, address, app='pi', state='live', labels=None, cwd=None):
        info = {'address': address, 'name': name, 'cwd': cwd or str(self.wt),
                'labels': labels if labels is not None else {'dotfiles.worker': 'fix'},
                'state': state, 'status': {'app': app, 'state': 'idle'}}
        (self.terms / f'{name}-{address}.json').write_text(json.dumps(info))
        return info

    def worker(self, app='pi', labels=None, cwd=None, state='live', address='t42'):
        return self.term('fix', address, app=app, state=state,
                         labels=labels if labels is not None else {'dotfiles.worker': 'fix', 'herdr.space': 'fix'},
                         cwd=cwd)

    # --- helpers ---
    def script(self, name, *args, env=None):
        return subprocess.run(['bash', str(SCRIPTS / name), *args], cwd=self.root,
                              env=env or self.env, capture_output=True, text=True, timeout=30)

    def sends(self):
        path = self.root / 'sends.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def calls(self):
        path = self.root / 'calls.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def assert_one_refusal(self, result):
        self.assertEqual(result.returncode, 1, result.stderr)
        lines = result.stderr.splitlines()
        self.assertEqual(len(lines), 1, result.stderr)
        self.assertTrue(lines[0].startswith('refuse: '), result.stderr)
        self.assertEqual(self.sends(), [])
        return lines[0]

    # --- cases ---
    def test_live_pi_worker_gets_the_text_once(self):
        self.worker()
        result = self.script('tell.sh', 'fix', 'fix', 'the', 'parser')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'sent to fix (t42)')
        self.assertEqual(self.sends(), [{'address': 't42', 'text': 'fix the parser'}])

    def test_watcher_program_is_refused(self):
        self.worker(app='sh')
        message = self.assert_one_refusal(self.script('tell.sh', 'fix', 'must', 'not', 'land'))
        self.assertIn('not a Pi chat (app=sh)', message)
        self.assertIn('hc get t42', message)

    def test_missing_live_terminal_is_refused(self):
        message = self.assert_one_refusal(self.script('tell.sh', 'fix', 'hi'))
        self.assertIn('has no live terminal', message)
        self.assertIn('close.sh', message)

    def test_ownership_and_cwd_changes_are_refused(self):
        self.worker(labels={'dotfiles.worker': 'other'})
        self.assert_one_refusal(self.script('tell.sh', 'fix', 'hi'))
        self.worker(labels=None, cwd='/somewhere/else')
        self.assert_one_refusal(self.script('tell.sh', 'fix', 'hi'))

    def test_live_watcher_next_to_the_worker_is_never_targeted(self):
        self.worker()
        self.term('lw-fix', 't43', app='sh', cwd=str(self.wt), labels={'dotfiles.watcher': 'fix'})
        result = self.script('tell.sh', 'fix', 'go', 'on')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.sends(), [{'address': 't42', 'text': 'go on'}])

    def test_restarted_worker_is_reached_by_its_unique_name(self):
        self.worker(address='t44')
        self.write_state('fix', 't42')  # recorded address is gone; the name is unique and live
        result = self.script('tell.sh', 'fix', 'after', 'restart')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.sends(), [{'address': 't44', 'text': 'after restart'}])

    def test_prompt_shim_maps_text_and_file(self):
        self.worker()
        self.assertEqual(self.script('prompt.sh', 'fix', '--text', 'hi').returncode, 0)
        brief = self.root / 'brief'
        brief.write_text('round two: fix the parser\n')
        self.assertEqual(self.script('prompt.sh', 'fix', '--file', str(brief)).returncode, 0)
        self.assertEqual(self.sends(), [{'address': 't42', 'text': 'hi'},
                                        {'address': 't42', 'text': 'round two: fix the parser'}])

    def test_file_and_empty_text(self):
        self.worker()
        brief = self.root / 'brief'
        brief.write_text('one line\n')
        self.assertEqual(self.script('tell.sh', 'fix', '--file', str(brief)).returncode, 0)
        self.assertEqual(self.script('tell.sh', 'fix').returncode, 2)
        self.assertEqual(self.script('tell.sh', 'fix', '--text', 'hi').returncode, 2)
        self.assertEqual(self.sends(), [{'address': 't42', 'text': 'one line'}])

    def test_watch_sh_starts_a_hidden_watcher(self):
        self.term('lead', 't1', labels={}, cwd=str(self.root / 'repo'))
        result = self.script('watch.sh', 'fix')
        self.assertEqual(result.returncode, 0, result.stderr)
        runs = [call for call in self.calls() if call[0] == 'run']
        watcher = next(call for call in runs if 'lw-fix' in call)
        self.assertIn('dotfiles.watcher=fix', watcher)
        for label in ('--name', 'lw-fix', '--rm', '--bg', '--no-parent'):
            self.assertIn(label, watcher)
        for unwanted in ('herdr.tab', 'herdr.space', 'ovis.'):
            self.assertFalse(any(unwanted in arg for arg in watcher), watcher)
        self.assertIn('t9', result.stdout)


class StdinNoticeTests(unittest.TestCase):
    def test_drain_stdin_reads_then_reports_quiet_and_eof(self):
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        os.write(write_fd, b'please fix the parser\n')
        self.assertIs(watch.drain_stdin(read_fd), True)
        self.assertIs(watch.drain_stdin(read_fd), False)
        os.close(write_fd)
        self.assertIsNone(watch.drain_stdin(read_fd))

    def test_notice_is_throttled_to_once_per_gap(self):
        self.assertTrue(watch.notice_due(0.0, float('-inf')))
        self.assertFalse(watch.notice_due(599.0, 0.0))
        self.assertTrue(watch.notice_due(watch.STDIN_GAP, 0.0))
        self.assertEqual(watch.STDIN_GAP, 600.0)

    def test_message_names_the_fix(self):
        message = watch.STDIN_MSG.format(slug='fix', name=watch.WATCHER_NAME.format('fix'))
        self.assertIn('lw-fix', message)
        self.assertIn('tell.sh fix', message)


if __name__ == '__main__':
    unittest.main()
