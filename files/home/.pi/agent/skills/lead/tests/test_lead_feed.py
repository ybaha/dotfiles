"""Tests for lead feed.sh and ensure_feed. Never contact real hc terminals."""
import _isolate  # noqa: F401  (first: sets PI_LEAD_TEST and temp state dirs)
import json
import os
import re
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
SCRIPTS = SKILL / 'scripts'
CLOSE_ALL = SKILL.parent / 'close-all' / 'scripts'

FAKE_HC = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
root = Path(os.environ['FAKE_HC_DIR'])
with (root / 'calls.jsonl').open('a') as f: f.write(json.dumps(args) + '\\n')
cmd = args[0]
TERMS = ('lead.json', 'terminal.json', 'watcher.json', 'feed.json')
def load(name):
    path = root / name
    return json.loads(path.read_text()) if path.exists() else None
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
    app = 'shell' if 'dotfiles.feed' in labels else 'pi'
    info = {'address': addr, 'name': value('--name'), 'cwd': value('--cwd'), 'labels': labels,
            'state': 'live', 'status': {'app': app, 'state': 'idle'}, 'argv': ['sh', '-c', args[-1]]}
    (root / fname).write_text(json.dumps(info))
    print(json.dumps({'address': info['address']}))
elif cmd == 'get':
    if os.environ.get('FAIL_LEAD_GET') and args[1] == os.environ.get('LEAD_ADDR', 't1'):
        sys.exit(3)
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


def _ppid(pid):
    try:
        for line in (Path(f'/proc/{pid}/status')).read_text().splitlines():
            if line.startswith('PPid:'):
                return int(line.split()[1])
    except OSError:
        return None
    return None


def proc_children(pid):
    kids = []
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        if _ppid(int(entry.name)) == pid:
            kids.append(int(entry.name))
    return kids


def descendant_pids(root_pid):
    seen = set()
    stack = [root_pid]
    out = []
    while stack:
        pid = stack.pop()
        for c in proc_children(pid):
            if c in seen:
                continue
            seen.add(c)
            out.append(c)
            stack.append(c)
    return out


def proc_cmdline(pid):
    try:
        return Path(f'/proc/{pid}/cmdline').read_bytes().replace(b'\0', b' ').decode('latin-1')
    except OSError:
        return ''


def pids_referencing_path(path_fragment):
    frag = str(path_fragment)
    out = []
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        cmd = proc_cmdline(pid)
        if frag in cmd:
            out.append(pid)
    return out


def leftover_tail_jq_for_path(path_fragment):
    return [
        pid for pid in pids_referencing_path(path_fragment)
        if re.search(r'\b(tail|jq)\b', proc_cmdline(pid))
    ]


def kill_pids(pids):
    for pid in sorted(set(pids), reverse=True):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def wait_until_no_tail_jq(path_fragment, timeout_sec):
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if not leftover_tail_jq_for_path(path_fragment):
            return []
        time.sleep(0.2)
    return leftover_tail_jq_for_path(path_fragment)


class FeedTestBase(unittest.TestCase):
    def tearDown(self):
        kill_pids(pids_referencing_path(self.root))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='lead-feed-')
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(lambda: kill_pids(pids_referencing_path(self.root)))
        self.root = Path(self.tmp.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        for name, source in [('hc', FAKE_HC), ('pi', '#!/bin/sh\nexit 99\n')]:
            path = self.bin / name
            path.write_text(source)
            path.chmod(0o700)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.state = self.root / 'state'
        self.state.mkdir()
        self.env = dict(
            os.environ,
            HOME=str(self.root / 'home'),
            PATH=str(self.bin) + os.pathsep + os.environ['PATH'],
            WORKTREE_WATCHERS_DIR=str(self.state),
            FAKE_HC_DIR=str(self.root),
            HC_TERMINAL_ID='t1',
            LEAD_ADDR='t1',
        )
        (self.root / 'lead.json').write_text(json.dumps({
            'address': 't1', 'name': 'lead', 'cwd': str(self.repo),
            'labels': {'herdr.space': 'lead-space', 'ovis.workspace': 'lead-space'},
            'state': 'live', 'status': {'app': 'pi', 'state': 'idle'},
        }))
        self.git('init', '-b', 'master')
        self.git('config', 'user.name', 't')
        self.git('config', 'user.email', 't@example.invalid')
        (self.repo / 'README').write_text('x\n')
        self.git('add', 'README')
        self.git('commit', '-m', 'base')
        self.brief = self.root / 'brief.txt'
        self.brief.write_text('do work\n')

    def git(self, *args):
        subprocess.run(['git', '-C', str(self.repo), *args], env=self.env,
                       capture_output=True, text=True, check=True, timeout=30)

    def script(self, name, *args, check=True, env=None, cwd=None):
        return subprocess.run(['bash', str(SCRIPTS / name), *args], cwd=cwd or self.repo,
                              env=env or self.env, capture_output=True, text=True,
                              check=check, timeout=120)

    def register_worker(self, slug, ts_base=1_700_000_000):
        wt = self.root / 'wt' / slug
        wt.mkdir(parents=True)
        (self.state / f'{slug}.json').write_text(json.dumps({
            'slug': slug, 'terminal': 't42', 'worktreePath': str(wt),
            'lead': {'terminal': 't1', 'cwd': str(self.repo)},
        }))
        inbox = self.state / 'inbox' / f'{slug}.jsonl'
        inbox.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({'ts': ts_base, 'slug': slug, 'kind': 'idle', 'msg': f'start {slug}'})
        inbox.write_text(line + '\n')

    def append_inbox(self, slug, kind, msg, ts=None):
        inbox = self.state / 'inbox' / f'{slug}.jsonl'
        ts = ts or int(time.time())
        with inbox.open('a') as handle:
            handle.write(json.dumps({'ts': ts, 'slug': slug, 'kind': kind, 'msg': msg}) + '\n')

    def calls(self):
        path = self.root / 'calls.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


class FeedScriptTests(FeedTestBase):
    def test_feed_follows_events_and_new_inbox(self):
        self.register_worker('a', 1_700_000_010)
        self.register_worker('b', 1_700_000_020)
        env = dict(self.env, FEED_POLL_SEC='1', FEED_LEAD_CHECK_SEC='60')
        outfile = self.root / 'feed-out.txt'
        with outfile.open('w') as handle:
            proc = subprocess.Popen(
                ['bash', str(SCRIPTS / 'feed.sh'), '--lead', 't1'],
                env=env, stdout=handle, stderr=subprocess.DEVNULL,
            )
            try:
                time.sleep(2)
                self.append_inbox('a', 'done', 'finished a', ts=1_700_000_100)
                time.sleep(2)
                self.register_worker('c', 1_700_000_030)
                self.append_inbox('c', 'idle', 'hello c', ts=1_700_000_110)
                time.sleep(3)
            finally:
                proc.send_signal(signal.SIGTERM)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                stray = wait_until_no_tail_jq(self.root, 5)
                self.assertEqual(stray, [], f'stray tail/jq after SIGTERM: {stray}')
        text = outfile.read_text()
        self.assertIn('feed for lead t1', text)
        self.assertRegex(text, r'\d{2}:\d{2} a idle start a')
        self.assertRegex(text, r'\d{2}:\d{2} a done finished a')
        self.assertRegex(text, r'\d{2}:\d{2} c idle hello c')

    def test_feed_cleanup_after_sigkill(self):
        self.register_worker('a', 1_700_000_010)
        self.register_worker('b', 1_700_000_020)
        env = dict(self.env, FEED_POLL_SEC='1', FEED_LEAD_CHECK_SEC='60')
        proc = subprocess.Popen(
            ['bash', str(SCRIPTS / 'feed.sh'), '--lead', 't1'],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        time.sleep(2)
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=5)
        stray = wait_until_no_tail_jq(self.root, 10)
        self.assertEqual(stray, [], f'stray tail/jq after SIGKILL: {stray}')

    def test_feed_exits_when_lead_gone(self):
        self.register_worker('a')
        lead = json.loads((self.root / 'lead.json').read_text())
        lead['state'] = 'finished'
        (self.root / 'lead.json').write_text(json.dumps(lead))
        env = dict(self.env, FEED_POLL_SEC='1', FEED_LEAD_CHECK_SEC='1')
        result = subprocess.run(
            ['bash', str(SCRIPTS / 'feed.sh'), '--lead', 't1'],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8,
        )
        self.assertEqual(result.returncode, 0)


class EnsureFeedEnvTests(FeedTestBase):
    def _ensure_feed_launch(self, env):
        subprocess.run(
            ['bash', '-c', f'source "{SCRIPTS}/lib.sh"; ensure_feed t1 "{self.repo}"'],
            env=env, cwd=str(self.repo), capture_output=True, text=True, timeout=30, check=True,
        )
        runs = [c for c in self.calls() if c and c[0] == 'run']
        feeds = [c for c in runs if any(str(x).startswith('dotfiles.feed=') for x in c)]
        self.assertEqual(len(feeds), 1)
        return feeds[0][-1]

    def test_ensure_feed_forwards_worktree_watchers_dir_when_set(self):
        launch = self._ensure_feed_launch(self.env)
        self.assertIn('WORKTREE_WATCHERS_DIR=', launch)
        self.assertIn(str(self.state), launch)

    def test_ensure_feed_omits_worktree_watchers_dir_when_unset(self):
        env = {k: v for k, v in self.env.items() if k != 'WORKTREE_WATCHERS_DIR'}
        launch = self._ensure_feed_launch(env)
        self.assertNotIn('WORKTREE_WATCHERS_DIR=', launch)


class SpawnFeedTests(FeedTestBase):
    def test_spawn_creates_one_feed_with_grouping(self):
        self.script('spawn.sh', '--slug', 'w1', '--brief', str(self.brief),
                    '--base', 'master', '--model', 'm', '--allow-model-override')
        runs = [c for c in self.calls() if c and c[0] == 'run']
        feeds = [c for c in runs if any(x.startswith('dotfiles.feed=') for x in c if '=' in str(x))]
        self.assertEqual(len(feeds), 1)
        feed = feeds[0]
        self.assertEqual(feed[:4], ['run', '--bg', '--no-parent', '--rm'])
        self.assertIn('--name', feed)
        name = feed[feed.index('--name') + 1]
        self.assertTrue(name.startswith('feed-'))
        labels = [x for x in feed if x.startswith('herdr.space=') or x.startswith('dotfiles.feed=')]
        self.assertIn('herdr.space=lead-space', feed)
        self.assertIn('dotfiles.feed=t1', feed)
        self.assertIn('ovis.tab=feed', feed)

    def test_second_spawn_does_not_create_second_feed(self):
        for slug in ('w1', 'w2'):
            self.script('spawn.sh', '--slug', slug, '--brief', str(self.brief),
                        '--base', 'master', '--model', 'm', '--allow-model-override')
        feeds = [c for c in self.calls() if c and c[0] == 'run' and 'dotfiles.feed=' in json.dumps(c)]
        self.assertEqual(len(feeds), 1)

    def test_feed_hidden_without_herdr_space(self):
        lead = json.loads((self.root / 'lead.json').read_text())
        lead['labels'] = {}
        (self.root / 'lead.json').write_text(json.dumps(lead))
        result = self.script('spawn.sh', '--slug', 'hid', '--brief', str(self.brief),
                             '--base', 'master', '--model', 'm', '--allow-model-override')
        self.assertIn('feed terminal feed-t1 is hidden', result.stderr)
        feed = next(c for c in self.calls() if c and c[0] == 'run' and 'dotfiles.feed=' in json.dumps(c))
        self.assertFalse(any(x.startswith('herdr.space=') for x in feed))


class IgnoreFeedTests(FeedTestBase):
    def setUp(self):
        super().setUp()
        self.register_worker('worker1')
        (self.root / 'feed.json').write_text(json.dumps({
            'address': 't99', 'name': 'feed-t1', 'state': 'live',
            'labels': {'dotfiles.feed': 't1'},
            'status': {'app': 'shell', 'state': 'idle'},
        }))
        wt = json.loads((self.state / 'worker1.json').read_text())['worktreePath']
        self.env['WT'] = wt
        subprocess.run(['git', '-C', wt, 'init', '-b', 'master'], capture_output=True, env=self.env)

    def test_status_ignores_feed_terminal(self):
        out = self.script('status.sh').stdout
        self.assertIn('worker1', out)
        self.assertNotIn('feed-t1', out)

    def test_list_merged_ignores_feed(self):
        out = subprocess.run(
            ['bash', str(CLOSE_ALL / 'list-merged.sh')],
            env=dict(self.env, LEAD_SCRIPTS_DIR=str(SCRIPTS)), cwd=self.repo,
            capture_output=True, text=True, timeout=30,
        ).stdout
        self.assertIn('worker1', out)
        self.assertNotIn('feed', out.lower().split('kept')[0] or out)

    def test_watch_gc_ignores_feed(self):
        out = self.script('watch-gc.sh').stdout
        self.assertNotIn('feed-t1', out)


def _assert_no_global_lead_feed_temp_procs():
    result = subprocess.run(
        ['ps', '-eo', 'pid,args'],
        capture_output=True, text=True, timeout=30, check=True,
    )
    lines = [
        line for line in result.stdout.splitlines()
        if '/tmp/lead-feed-' in line and 'grep' not in line
    ]
    if lines:
        raise AssertionError('leftover /tmp/lead-feed- processes:\n' + '\n'.join(lines))


if __name__ == '__main__':
    try:
        unittest.main()
    finally:
        _assert_no_global_lead_feed_temp_procs()

