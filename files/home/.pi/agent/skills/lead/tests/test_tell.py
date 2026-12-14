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
import watch  # noqa: E402  (module: drain_stdin/check_typed_input/notice_due)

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
    rest = args[1:]
    if '--' in rest:
        rest = [item for item in rest if item != '--']
    elif len(rest) > 1 and rest[1].startswith('-'):
        print("error: unexpected argument '%s' found" % rest[1], file=sys.stderr)
        sys.exit(2)
    if os.environ.get('FAKE_HC_SEND_FAIL'):
        print('send failed: terminal is not accepting input', file=sys.stderr)
        sys.exit(1)
    with (root / 'sends.jsonl').open('a') as handle:
        handle.write(json.dumps({'address': rest[0], 'text': rest[1]}) + '\\n')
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

    def test_ambiguous_worker_name_is_refused(self):
        self.worker(address='t42')
        self.term('fix', 't44')
        message = self.assert_one_refusal(self.script('tell.sh', 'fix', 'hi'))
        self.assertIn('has no unique live terminal', message)
        self.assertIn('several named fix', message)

    def test_missing_worker_state_is_a_usage_error(self):
        result = self.script('tell.sh', 'gone', 'hi')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('no worker state for gone', result.stderr)
        self.assertEqual(self.sends(), [])

    def test_text_starting_with_a_dash_is_sent(self):
        self.worker()
        self.assertEqual(self.script('prompt.sh', 'fix', '--text', '- also fix the lexer').returncode, 0)
        self.assertEqual(self.script('tell.sh', 'fix', '--', '- x').returncode, 0)
        self.assertEqual(self.script('tell.sh', 'fix', '-1', 'wrong').returncode, 0)
        self.assertEqual([send['text'] for send in self.sends()],
                         ['- also fix the lexer', '- x', '-1 wrong'])

    def test_a_brief_starting_with_dashes_reaches_the_worker(self):
        # The 2026-12-14 incident: `hc send` read `---\nslug: …` as an unknown option, so five
        # workers never got their brief. tell.sh sends after `--`, so the text is text.
        self.worker()
        brief = self.root / 'brief.md'
        brief.write_text('---\nslug: fix\nkind: code\n---\nDo the thing.\n')
        result = self.script('tell.sh', 'fix', '--file', str(brief))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.sends(), [{'address': 't42', 'text': brief.read_text().rstrip('\n')}])
        send = next(call for call in self.calls() if call[0] == 'send')
        self.assertEqual(send[:3], ['send', 't42', '--'])

    def test_the_fake_hc_behaves_like_clap_about_option_looking_text(self):
        self.worker()
        refused = subprocess.run([str(self.hc), 'send', 't42', '---\nslug: fix'],
                                 env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(refused.returncode, 2, refused.stdout)
        self.assertIn('unexpected argument', refused.stderr)
        self.assertEqual(self.sends(), [])
        accepted = subprocess.run([str(self.hc), 'send', 't42', '--', '---\nslug: fix'],
                                  env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertEqual([send['text'] for send in self.sends()], ['---\nslug: fix'])

    def test_hc_send_failure_folds_its_stderr_into_one_line(self):
        self.worker()
        result = self.script('tell.sh', 'fix', 'hi', env=dict(self.env, FAKE_HC_SEND_FAIL='1'))
        message = self.assert_one_refusal(result)
        self.assertIn('hc send to t42 failed', message)
        self.assertIn('send failed: terminal is not accepting input', message)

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

    def test_recorded_watcher_address_never_wins_over_the_live_worker(self):
        # The 2026-12-12 incident: the state file recorded the watcher (t43, app sh) as the terminal.
        self.worker()
        self.term('lw-fix', 't43', app='sh', labels={'dotfiles.watcher': 'fix'})
        self.write_state('fix', 't43')
        result = self.script('tell.sh', 'fix', 'round', 'two')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.sends(), [{'address': 't42', 'text': 'round two'}])

    def test_recorded_watcher_without_a_live_worker_is_refused(self):
        self.term('lw-fix', 't43', app='sh', labels={'dotfiles.watcher': 'fix'})
        self.write_state('fix', 't43')
        message = self.assert_one_refusal(self.script('tell.sh', 'fix', 'hi'))
        self.assertIn('not a Pi chat (app=sh)', message)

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
        self.assertEqual(self.script('tell.sh', 'fix', '-h').returncode, 2)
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


class WatcherInputTests(unittest.TestCase):
    """check_typed_input: the main-loop step that notices input typed into the watcher tab."""

    slug = 'fix'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='lead-watch-input-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / f'{self.slug}.json').write_text(json.dumps({
            'slug': self.slug, 'terminal': 't42', 'worktreePath': str(self.root / 'wt'),
            'base': 'master', 'group': None, 'next': False,
            'lead': {'terminal': 't1', 'cwd': str(self.root)}}))

    def pipe(self):
        read_fd, write_fd = os.pipe()
        for fd in (read_fd, write_fd):
            self.addCleanup(self.close_quietly, fd)
        return read_fd, write_fd

    @staticmethod
    def close_quietly(fd):
        try:
            os.close(fd)
        except OSError:
            pass

    def events(self):
        return watch.read_inbox(self.root, self.slug)

    def test_typed_input_is_reported_once_per_gap(self):
        read_fd, write_fd = self.pipe()
        os.write(write_fd, b'fix the parser\n')
        fd, last = watch.check_typed_input(read_fd, self.root, self.slug, float('-inf'), 1000.0)
        self.assertEqual(fd, read_fd)
        [event] = self.events()
        self.assertEqual(event['kind'], 'failed')
        self.assertEqual(event['source'], 'watcher')
        self.assertIn(f'tell.sh {self.slug}', event['summary'])
        self.assertIn(watch.WATCHER_NAME.format(self.slug), event['summary'])

        # A second message inside the 10-minute gap adds no event.
        os.write(write_fd, b'and the lexer\n')
        self.assertEqual(watch.check_typed_input(fd, self.root, self.slug, last, 1300.0),
                         (read_fd, 1000.0))
        self.assertEqual(len(self.events()), 1)

        # After the gap the next message is reported again.
        os.write(write_fd, b'still wrong\n')
        fd, last = watch.check_typed_input(fd, self.root, self.slug, last, 1600.0)
        self.assertEqual(last, 1600.0)
        self.assertEqual(len(self.events()), 2)

    def test_data_and_immediate_eof_keeps_the_notice_then_stops(self):
        read_fd, write_fd = self.pipe()
        os.write(write_fd, b'fix the parser\n')
        os.close(write_fd)
        fd, last = watch.check_typed_input(read_fd, self.root, self.slug, float('-inf'), 1000.0)
        self.assertEqual(fd, read_fd)
        self.assertEqual(len(self.events()), 1)
        # The end of input is reported by the next call, which stops the stdin check.
        self.assertEqual(watch.check_typed_input(fd, self.root, self.slug, last, 5000.0),
                         (-1, last))
        self.assertEqual(len(self.events()), 1)

    def test_disabled_fd_does_nothing(self):
        self.assertEqual(watch.check_typed_input(-1, self.root, self.slug, 1000.0, 5000.0),
                         (-1, 1000.0))
        self.assertEqual(self.events(), [])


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
