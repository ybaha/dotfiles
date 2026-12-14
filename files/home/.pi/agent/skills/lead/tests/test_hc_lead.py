"""Exercise lead scripts against a fake hc; never contact a running terminal."""
import _isolate  # noqa: F401  (first: sets PI_LEAD_TEST and temp state dirs)
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'

FAKE_HC = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
root = Path(os.environ['FAKE_HC_DIR'])
with (root / 'calls.jsonl').open('a') as f: f.write(json.dumps(args) + '\\n')
cmd = args[0]
def load(name):
    path = root / name
    return json.loads(path.read_text()) if path.exists() else None
TERMS = ('lead.json', 'terminal.json', 'watcher.json', 'feed.json')
def all_infos():
    return [info for name in TERMS for info in [load(name)] if info]
def find(target):
    for name in TERMS:
        info = load(name)
        if info and target in (info.get('address'), info.get('name')):
            return name, info
    return None, None
if cmd == 'ls':
    if os.environ.get('FAIL_LS'): sys.exit(2)
    # like the real hc ls: no labels
    print(json.dumps({'terminals': [{k: v for k, v in info.items() if k != 'labels'} for info in all_infos()]}))
elif cmd == 'run':
    def value(flag): return args[args.index(flag) + 1]
    labels = dict(args[i + 1].split('=', 1) for i, a in enumerate(args) if a == '--label')
    if 'dotfiles.feed' in labels:
        fname, addr = 'feed.json', os.environ.get('FAKE_FEED_ADDRESS', 't44')
    elif 'dotfiles.watcher' in labels:
        fname, addr = 'watcher.json', 't43'
    else:
        fname = 'terminal.json'
        addr = os.environ.get('FAKE_ADDRESS', 't42')
    info = {'address': addr, 'name':value('--name'), 'cwd':value('--cwd'), 'labels':labels,
            'state':'live', 'status':{'app':'pi', 'state':'idle'}, 'argv':['sh', '-c', args[-1]]}
    (root / fname).write_text(json.dumps(info))
    print(json.dumps({'address': info['address']}))
elif cmd == 'get':
    name, info = find(args[1])
    if not info: sys.exit(3)
    print(json.dumps(info))
elif cmd == 'kill':
    name, info = find(args[1])
    if info:
        info['state'] = 'finished'
        (root / name).write_text(json.dumps(info))
    print('{}')
elif cmd == 'send':
    name, info = find(args[1])
    if info:
        info['status']['state'] = 'working'
        info['turn'] = info.get('turn', 0) + 1
        (root / name).write_text(json.dumps(info))
    print('{}')
elif cmd in ('wait', 'rm'): print('{}')
else: sys.exit(99)
'''


class LeadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='hc-lead-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / 'node bin'
        self.bin.mkdir()
        for name, source in [('hc', FAKE_HC), ('pi', '#!/bin/sh\nexit 99\n')]:
            path = self.bin / name
            path.write_text(source)
            path.chmod(0o700)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.env = dict(os.environ, HOME=str(self.root / 'home'),
                        PATH=str(self.bin) + os.pathsep + os.environ['PATH'],
                        WORKTREE_WATCHERS_DIR=str(self.root / 'state'),
                        LEDGER_DIR=str(self.root / 'home/.pi/agent/state/ledger'),
                        FAKE_HC_DIR=str(self.root), HC_TERMINAL_ID='t1')
        self.git('init', '-b', 'master')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')
        (self.repo / 'README').write_text('base\n')
        self.git('add', 'README')
        self.git('commit', '-m', 'base')
        self.git('branch', 'chosen-base')
        (self.repo / 'README').write_text('later\n')
        self.git('commit', '-am', 'later')
        self.brief = self.root / 'brief'
        self.brief.write_text('Inspect only. Do not edit.\n')
        (self.root / 'lead.json').write_text(json.dumps({
            'address': 't1', 'name': 'lead', 'cwd': str(self.repo),
            'labels': {'herdr.space': 'lead-space', 'ovis.workspace': 'lead-space'},
            'state': 'live', 'status': {'app': 'pi', 'state': 'idle'},
        }))

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.repo), *args], env=self.env,
                              capture_output=True, text=True, check=True, timeout=10).stdout.strip()

    def script(self, name, *args, check=True, env=None):
        return subprocess.run(['bash', str(SCRIPTS / name), *args], cwd=self.repo, env=env or self.env,
                              capture_output=True, text=True, check=check, timeout=15)

    def spawn(self):
        return self.script('spawn.sh', '--slug', 'fix', '--brief', str(self.brief),
                           '--base', 'chosen-base', '--model', 'test/model:high', '--allow-model-override')

    def calls(self):
        return [json.loads(line) for line in (self.root / 'calls.jsonl').read_text().splitlines()]

    def sent_text(self):
        """The pinned brief: the authored body, plus the where-you-work section spawn.sh adds."""
        return (self.root / 'state/briefs/fix.md').read_text().rstrip('\n')

    def test_spawn_group_next_ledger_and_deprecated_wake(self):
        ledger = self.root / 'home/.pi/agent/state/ledger'
        ledger.mkdir(parents=True)
        (ledger / 'repo.json').write_text(json.dumps({'project': 'repo', 'next_id': 1, 'items': []}))
        out = self.script('spawn.sh', '--slug', 'fix', '--brief', str(self.brief), '--group', 'phase1', '--next',
                          '--base', 'chosen-base', '--model', 'test/model:high', '--allow-model-override', '--wake')
        self.assertIn('--wake is deprecated and ignored', out.stderr)
        state = json.loads((self.root / 'state/fix.json').read_text())
        self.assertEqual((state['group'], state['next'], state['ledgerProject']), ('phase1', True, 'repo'))
        self.assertNotIn('wake', state)
        items = json.loads((ledger / 'repo.json').read_text())['items']
        self.assertEqual([(i['kind'], i['status'], i['ref']) for i in items], [('running', 'open', 'fix')])
        self.assertIn('group phase1', items[0]['text'])
        self.script('close.sh', 'fix', '--force')
        items = json.loads((ledger / 'repo.json').read_text())['items']
        self.assertEqual([i['status'] for i in items], ['done'])

    def test_spawn_solo_without_ledger(self):
        self.spawn()
        state = json.loads((self.root / 'state/fix.json').read_text())
        self.assertEqual((state['group'], state['next']), (None, False))
        self.assertFalse((self.root / 'home/.pi/agent/state/ledger/repo.json').exists())
        bad = self.script('spawn.sh', '--slug', 'two', '--brief', str(self.brief), '--group', 'Bad Group', check=False)
        self.assertEqual(bad.returncode, 2)
        self.assertIn('invalid group', bad.stderr)

    def test_watch_sh_wake_flags_are_ignored(self):
        self.spawn()
        out = self.script('watch.sh', 'fix', '--wake')
        self.assertIn('deprecated and ignored', out.stderr)
        self.assertNotIn('wake', json.loads((self.root / 'state/fix.json').read_text()))

    def test_spawn_labels_path_base_prompt_and_status(self):
        self.spawn()
        state = json.loads((self.root / 'state/fix.json').read_text())
        self.assertEqual(state['terminal'], 't42')
        self.assertEqual(state['lead']['terminal'], 't1')
        wt = Path(state['worktreePath'])
        self.assertEqual((wt / 'README').read_text(), 'base\n')
        run = next(c for c in self.calls() if c[0] == 'run')
        self.assertEqual(run[:3], ['run', '--bg', '--no-parent'])
        for label in ('herdr.space=fix', 'herdr.tab=fix:t1', 'ovis.workspace=fix', 'dotfiles.worker=fix'):
            self.assertIn(label, run)
        self.assertIn("PATH='" + str(self.bin) + "':$PATH ", run[-1])
        self.assertIn("LEAD_WORKER_WORKTREE=", run[-1])
        self.assertIn(" LEAD_WORKER_MAIN=", run[-1])
        self.assertIn(" exec ", run[-1])
        self.assertEqual([c for c in self.calls() if c[0] == 'send'],
                         [['send', 't42', '--', self.sent_text()]])
        self.assertIn('## Where you work (added by spawn.sh)', self.sent_text())
        self.assertIn(self.brief.read_text().rstrip(), self.sent_text())
        self.assertIn('working', self.script('status.sh').stdout)
        self.assertFalse((wt / '.herdr-watcher.pid').exists())

    def test_spawn_no_watch_skips_watcher(self):
        result = self.script('spawn.sh', '--slug', 'nw', '--brief', str(self.brief),
                               '--base', 'chosen-base', '--model', 'test/model:high',
                               '--allow-model-override', '--no-watch')
        self.assertIn('no completion watcher', result.stderr)
        runs = [c for c in self.calls() if c[0] == 'run']
        self.assertEqual(len(runs), 1)
        self.assertIn('dotfiles.worker=nw', runs[0])
        self.assertNotIn('dotfiles.watcher', str(runs[0]))

    def test_spawn_starts_a_watcher_for_the_lead_before_the_first_prompt(self):
        self.spawn()
        calls = self.calls()
        runs = [c for c in calls if c[0] == 'run']
        self.assertEqual(len(runs), 3)
        watcher = runs[1]
        feed = runs[2]
        self.assertIn('dotfiles.feed=t1', feed)
        self.assertIn('--rm', feed)
        self.assertEqual(watcher[:3], ['run', '--bg', '--no-parent'])
        self.assertIn('--rm', watcher)
        self.assertIn('dotfiles.watcher=fix', watcher)
        self.assertIn('lw-fix', watcher)
        self.assertIn('watch.py', watcher[-1])
        self.assertIn('--slug fix', watcher[-1])
        self.assertLess(calls.index(runs[1]), calls.index(['send', 't42', '--', self.sent_text()]))
        again = self.script('watch.sh', 'fix').stdout
        self.assertIn('already running', again)
        self.assertEqual(len([c for c in self.calls() if c[0] == 'run']), 3)

    def test_no_watcher_without_a_lead_terminal_but_it_can_be_pointed_later(self):
        env = {k: v for k, v in self.env.items() if k != 'HC_TERMINAL_ID'}
        result = self.script('spawn.sh', '--slug', 'fix', '--brief', str(self.brief), '--base', 'chosen-base', env=env)
        self.assertIn('nobody is told', result.stderr)
        self.assertEqual(len([c for c in self.calls() if c[0] == 'run']), 1)
        self.script('watch.sh', 'fix', '--lead', 't9z')
        self.assertEqual(json.loads((self.root / 'state/fix.json').read_text())['lead']['terminal'], 't9z')
        self.assertEqual(len([c for c in self.calls() if c[0] == 'run']), 2)

    def test_base_36_hc_addresses_are_local_terminals(self):
        self.env['FAKE_ADDRESS'] = 't3s'
        out = self.spawn()
        self.assertNotIn('nobody is told', out.stderr)
        self.assertEqual([c for c in self.calls() if c[0] == 'send'],
                         [['send', 't3s', '--', self.sent_text()]])
        self.script('prompt.sh', 'fix', '--text', 'again')
        self.script('close.sh', 'fix')
        self.assertIn(['kill', 't3s'], self.calls())

    def test_prompt_not_repeated(self):
        self.spawn()
        self.script('prompt.sh', 'fix', '--text', 'follow up')
        self.assertEqual(len([c for c in self.calls() if c == ['send', 't42', '--', 'follow up']]), 1)

    def test_restarted_worker_is_resolved_by_name_and_verified(self):
        self.spawn()
        info = json.loads((self.root / 'terminal.json').read_text())
        info['address'] = 't43'
        (self.root / 'terminal.json').write_text(json.dumps(info))
        self.script('prompt.sh', 'fix', '--text', 'after restart')
        self.assertIn(['send', 't43', '--', 'after restart'], self.calls())
        self.assertIn('working', self.script('status.sh', env=dict(self.env, HC_TERMINAL_ID='t9')).stdout)
        self.script('close.sh', 'fix')
        self.assertIn(['kill', 't43'], self.calls())

    def test_prompt_refuses_changed_ownership(self):
        self.spawn()
        info = json.loads((self.root / 'terminal.json').read_text())
        info['cwd'] = '/someone-else'
        (self.root / 'terminal.json').write_text(json.dumps(info))
        result = self.script('prompt.sh', 'fix', '--text', 'must not send', check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(c == ['send', 't42', '--', 'must not send'] for c in self.calls()))

    def test_close_retains_worktree_and_branch(self):
        self.spawn()
        state = json.loads((self.root / 'state/fix.json').read_text())
        out = self.script('close.sh', 'fix')
        self.assertIn('retained:', out.stdout)
        self.assertTrue(Path(state['worktreePath']).is_dir())
        self.git('show-ref', '--verify', 'refs/heads/worktree/fix')
        self.assertFalse((self.root / 'state/fix.json').exists())
        # its completion watcher goes first, so closing is not reported to the lead as an exit
        self.assertEqual([c[:2] for c in self.calls() if c[0] in ('kill', 'rm')],
                         [['kill', 't43'], ['rm', 't43'], ['kill', 't42'], ['rm', 't42']])

    def test_close_refuses_wrong_terminal_even_force(self):
        self.spawn()
        info = json.loads((self.root / 'terminal.json').read_text())
        info['labels'] = {}
        (self.root / 'terminal.json').write_text(json.dumps(info))
        result = self.script('close.sh', 'fix', '--force', check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(c[0] == 'kill' for c in self.calls()))
        self.assertTrue((self.root / 'state/fix.json').exists())

    def test_inventory_failure_does_not_create_worktree(self):
        result = self.script('spawn.sh', '--slug', 'fix', '--brief', str(self.brief),
                             check=False, env=dict(self.env, FAIL_LS='1'))
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / 'home/.herdr/worktrees/repo/fix').exists())


if __name__ == '__main__':
    unittest.main()
