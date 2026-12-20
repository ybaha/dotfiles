"""Tests for where.sh (lead catch-up view).

Run: cd tests && timeout 120 python3 -m unittest -v test_lead_where
"""
import _isolate  # noqa: F401  (first: sets PI_LEAD_TEST and temp state dirs)
import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / 'scripts'
FAKE_HC_BIN = HERE / 'bin'
LEAD = 't1'

sys.path.insert(0, str(HERE.parent / 'lib'))
import verify  # noqa: E402  (the result format where.py reads; write tests through it)


def load_where():
    """where.py as a module, for the helpers that are easier to call than to run."""
    import importlib.util
    spec = importlib.util.spec_from_file_location('where_mod', HERE.parent / 'lib' / 'where.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WhereTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'state'
        self.root.mkdir()
        self.ledger = Path(self.tmp.name) / 'ledger'
        self.ledger.mkdir()
        self.plans = Path(self.tmp.name) / 'plans'
        self.plans.mkdir()
        self.fake = Path(self.tmp.name) / 'fake'
        self.fake.mkdir()
        self.repo = Path(self.tmp.name) / 'myproj'
        self.repo.mkdir()
        self.env = {
            **os.environ,
            'FAKE_HC_DIR': str(self.fake),
            'WORKTREE_WATCHERS_DIR': str(self.root),
            'LEDGER_DIR': str(self.ledger),
            'LEAD_PLANS_DIR': str(self.plans),
            'HC_TERMINAL_ID': LEAD,
            'PATH': f'{FAKE_HC_BIN}:{os.environ["PATH"]}',
            'PI_SESSIONS_DIR': str(Path(self.tmp.name) / 'sessions'),
        }
        self.terms = {LEAD: {'name': 'lead', 'status': 'idle', 'state': 'live'}}
        self.flush_hc()
        subprocess.run(['git', '-C', str(self.repo), 'init', '-q', '-b', 'master'], check=True,
                       env={**self.env, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t',
                            'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t'})
        (self.repo / 'f').write_text('base\n')
        subprocess.run(['git', '-C', str(self.repo), 'add', '-A'], check=True, env=self.env)
        subprocess.run(['git', '-C', str(self.repo), 'commit', '-qm', 'base'], check=True, env=self.env)

    def flush_hc(self):
        (self.fake / 'state.json').write_text(json.dumps({'terminals': self.terms, 'events': []}))

    def worker(self, slug, addr, status='idle', wt=None, lead_terminal=LEAD, lead_cwd=None, repo=None,
               base_sha=None, fix=None):
        lead_cwd = lead_cwd or str(self.repo)
        repo = repo or str(self.repo)
        self.terms[addr] = {'name': slug, 'status': status, 'state': 'live', 'status_ms': 0}
        state = {
            'slug': slug, 'terminal': addr, 'worktreePath': str(wt) if wt else None,
            'repoRoot': repo, 'base': 'master',
            'lead': {'terminal': lead_terminal, 'cwd': lead_cwd}}
        if base_sha:
            state['baseSha'] = base_sha
        if fix is not None:
            state['fix'] = fix
        (self.root / f'{slug}.json').write_text(json.dumps(state))
        self.flush_hc()

    def write_done(self, slug, age_s=0):
        directory = self.root / 'done'
        directory.mkdir(exist_ok=True)
        at = datetime.now(timezone.utc) - timedelta(seconds=age_s)
        (directory / f'{slug}.json').write_text(json.dumps(
            {'slug': slug, 'sha': '', 'ahead': 0, 'dirty': 0, 'note': '',
             'at': at.strftime('%Y-%m-%dT%H:%M:%SZ')}))

    def write_verify(self, slug, head='', ok=True, reasons=(), at=0.0, limited=False):
        directory = self.root / 'verify'
        directory.mkdir(exist_ok=True)
        result = verify.VerifyResult(
            v=verify.VERSION, slug=slug, ok=ok, at=at, head=head, base='b' * 40, ahead=1, dirty=0,
            kind='code', limited=limited, outside=(), check=None, reasons=tuple(reasons))
        (directory / f'{slug}.json').write_text(json.dumps(verify.to_dict(result)))

    def write_verifying(self, slug):
        directory = self.root / 'verify'
        directory.mkdir(exist_ok=True)
        (directory / f'{slug}.running').write_text(f'{os.getpid()}\n')

    def finished_worker(self, slug, addr, ahead=1, age_s=0, verified=True):
        """A worker with a done marker; without a verify result it reads as not verified."""
        wt = self.make_wt(slug, ahead=ahead)
        self.worker(slug, addr, status='done', wt=wt)
        self.write_done(slug, age_s=age_s)
        if verified:
            self.write_verify(slug, head=self.branch_head(slug))
        return wt

    def write_plan(self, name, tasks, project='myproj', raw=None):
        directory = self.plans / project
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f'{name}.json'
        if raw is not None:
            path.write_text(raw)
            return path
        path.write_text(json.dumps({
            'v': 1, 'project': project, 'name': name, 'repo': str(self.repo),
            'base': 'master', 'merge_required': False,
            'tasks': [{'slug': slug, 'brief': f'/tmp/{slug}.md', 'role': 'impl', 'group': None,
                       'blocked_by': list(deps), 'status': status}
                      for slug, status, deps in tasks],
        }))
        return path

    def branch_head(self, slug):
        return subprocess.run(['git', '-C', str(self.repo), 'rev-parse', f'worktree/{slug}'],
                              capture_output=True, text=True, env=self.env, check=True).stdout.strip()

    def write_ledger(self, items, project='myproj', next_id=None):
        doc = {
            'project': project,
            'next_id': next_id or (max((i['id'] for i in items), default=0) + 1),
            'updated_at': 100,
            'items': items,
        }
        (self.ledger / f'{project}.json').write_text(json.dumps(doc))

    def run_where(self, *args, cwd=None, env=None):
        return subprocess.run([str(SCRIPTS / 'where.sh'), *args],
                              capture_output=True, text=True, env=env or self.env,
                              cwd=cwd or str(self.repo), timeout=60)

    def shim_env(self, **scripts):
        """PATH with a shim dir in front of the fake bin dir: {name: shell body}."""
        directory = Path(self.tmp.name) / 'shim'
        directory.mkdir(exist_ok=True)
        for name, body in scripts.items():
            path = directory / name
            path.write_text('#!/bin/sh\n' + body)
            path.chmod(0o755)
        return {**self.env, 'PATH': f'{directory}:{self.env["PATH"]}'}

    def make_wt(self, slug, ahead=1, dirty=False, merged=False):
        wt = Path(self.tmp.name) / f'wt-{slug}'
        env = {**self.env, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t',
               'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t'}
        subprocess.run(['git', '-C', str(self.repo), 'branch', f'worktree/{slug}'], check=True,
                       env=env, capture_output=True)
        subprocess.run(['git', '-C', str(self.repo), 'worktree', 'add', '-q', str(wt), f'worktree/{slug}'],
                       check=True, env=env)
        for _ in range(ahead):
            (wt / f'c-{slug}-{_}').write_text('x')
            subprocess.run(['git', '-C', str(wt), 'add', '-A'], check=True, env=env)
            subprocess.run(['git', '-C', str(wt), 'commit', '-qm', f'c{_}'], check=True, env=env)
        if dirty:
            (wt / 'dirty').write_text('d')
        if merged:
            subprocess.run(['git', '-C', str(self.repo), 'merge', '--no-ff', '-qm', f'merge {slug}',
                            f'worktree/{slug}'], check=True, env=env)
        return wt

    def test_nothing_open(self):
        out = self.run_where().stdout
        self.assertEqual(out.strip(), 'nothing open')

    def test_needs_you_ledger_and_error_worker(self):
        self.write_ledger([{'id': 1, 'kind': 'need', 'text': 'ship?', 'rec': 'yes', 'status': 'open',
                            'updated_at': 200, 'asked_at': 200}])
        self.worker('err', 't2', status='error')
        out = self.run_where().stdout
        self.assertIn('NEEDS YOU:', out)
        self.assertIn('#1 ship? (rec: yes)', out)
        self.assertIn('worker error: err', out)
        self.assertLess(out.index('NEEDS YOU'), out.index('worker error:'))

    def test_done_unverified_done_marker_unmerged(self):
        wt = self.make_wt('ship', ahead=2)
        self.worker('ship', 't2', status='done', wt=wt)
        (self.root / 'done').mkdir(exist_ok=True)
        (self.root / 'done' / 'ship.json').write_text('{}')
        out = self.run_where().stdout
        self.assertIn('DONE, UNVERIFIED: ship (not verified)', out)
        self.assertNotIn('VERIFIED, WAITING FOR MERGE', out)

    def test_verified_waiting_for_merge_shows_ahead_and_age(self):
        wt = self.make_wt('vf', ahead=3)
        self.worker('vf', 't2', status='done', wt=wt)
        self.write_done('vf', age_s=2 * 3600)
        self.write_verify('vf', head=self.branch_head('vf'))
        out = self.run_where().stdout
        self.assertIn('VERIFIED, WAITING FOR MERGE: vf (3 ahead, 2h)', out)
        self.assertNotIn('DONE, UNVERIFIED', out)

    def test_done_unverified_verify_failed_shows_first_reason(self):
        wt = self.make_wt('bad', ahead=1)
        self.worker('bad', 't2', status='done', wt=wt)
        self.write_done('bad', age_s=40 * 60)
        reason = 'check failed (rc 1): 12 files outside the brief files, fix the globs now'
        self.write_verify('bad', head=self.branch_head('bad'), ok=False, reasons=(reason, 'second'))
        out = self.run_where().stdout
        self.assertIn('DONE, UNVERIFIED: bad (verify failed: ' + reason[:49] + '…, 40m)', out)
        self.assertNotIn('second', out)

    def test_done_unverified_limited_verify_says_no_brief_header(self):
        """A worker with no brief header cannot be checked: the entry says why, not "verify failed"."""
        wt = self.make_wt('nh', ahead=1)
        self.worker('nh', 't2', status='done', wt=wt)
        self.write_done('nh', age_s=10 * 60)
        self.write_verify('nh', head=self.branch_head('nh'), ok=False, limited=True,
                          reasons=('no brief header',))
        out = self.run_where().stdout
        self.assertIn('DONE, UNVERIFIED: nh (no brief header, 10m)', out)
        self.assertNotIn('verify failed', out)
        self.assertNotIn('VERIFIED, WAITING FOR MERGE', out)

    def test_done_unverified_verifying(self):
        wt = self.make_wt('ver', ahead=1)
        self.worker('ver', 't2', status='done', wt=wt)
        self.write_done('ver', age_s=5 * 60)
        self.write_verifying('ver')
        self.assertIn('DONE, UNVERIFIED: ver (verifying, 5m)', self.run_where().stdout)

    def test_done_unverified_not_verified(self):
        wt = self.make_wt('none', ahead=1)
        self.worker('none', 't2', status='done', wt=wt)
        self.write_done('none', age_s=3600)
        self.assertIn('DONE, UNVERIFIED: none (not verified, 1h)', self.run_where().stdout)

    def test_done_unverified_stale_verify(self):
        wt = self.make_wt('old', ahead=1)
        self.worker('old', 't2', status='done', wt=wt)
        self.write_done('old', age_s=2 * 3600)
        self.write_verify('old', head='0' * 40)
        self.assertIn('DONE, UNVERIFIED: old (stale verify, 2h)', self.run_where().stdout)

    def test_done_unverified_oldest_first(self):
        for slug, age in (('newer', 10 * 60), ('older', 3 * 24 * 3600)):
            wt = self.make_wt(slug, ahead=1)
            self.worker(slug, f't-{slug}', status='done', wt=wt)
            self.write_done(slug, age_s=age)
            self.write_verify(slug, head=self.branch_head(slug), ok=False, reasons=('nope',))
        out = self.run_where().stdout
        self.assertIn('older (verify failed: nope, 3d)', out)
        self.assertIn('newer (verify failed: nope, 10m)', out)
        self.assertLess(out.index('older ('), out.index('newer ('))

    def test_merged_and_clean_live_worker_lists_close_all(self):
        wt = self.make_wt('mc', ahead=1, merged=True)
        base_sha = subprocess.run(['git', '-C', str(self.repo), 'rev-parse', 'HEAD^1'],
                                  capture_output=True, text=True, env=self.env,
                                  check=True).stdout.strip()
        self.worker('mc', 't2', status='idle', wt=wt, base_sha=base_sha)
        out = self.run_where().stdout
        self.assertIn('merged and clean: mc → /skill:close-all', out)
        self.assertNotIn('VERIFIED, WAITING FOR MERGE', out)
        self.assertNotIn('DONE, UNVERIFIED', out)

    def test_fresh_worker_at_base_is_not_merged_and_clean(self):
        """spawn.sh branches at the base sha: an untouched worker only looks merged."""
        base_sha = subprocess.run(['git', '-C', str(self.repo), 'rev-parse', 'HEAD'],
                                  capture_output=True, text=True, env=self.env,
                                  check=True).stdout.strip()
        subprocess.run(['git', '-C', str(self.repo), 'branch', 'worktree/fresh', base_sha],
                       check=True, env=self.env, capture_output=True)
        self.worker('fresh', 't2', status='working', base_sha=base_sha)
        out = self.run_where().stdout
        self.assertNotIn('merged and clean', out)
        self.assertNotIn('close-all', out)
        self.assertIn('RUNNING: fresh', out)

    def test_plan_line_counts_and_no_hint_without_ready(self):
        self.worker('b', 't2', status='working')
        self.write_plan('p', [('a', 'verified', ()), ('b', 'running', ('a',)), ('c', 'pending', ('b',))])
        out = self.run_where().stdout
        self.assertIn('PLAN p: 1/3 verified, 1 running, 1 blocked', out)
        self.assertNotIn('plan.sh next', out)

    def test_plan_line_ready_hint(self):
        self.write_plan('r', [('a', 'verified', ()), ('b', 'pending', ('a',))])
        self.assertIn('PLAN r: 1/2 verified, 1 ready (plan.sh next r)', self.run_where().stdout)

    def test_plan_line_complete_is_not_shown(self):
        """A plan with nothing left to do stays silent, so the view can still say nothing open."""
        self.write_plan('q', [('x', 'verified', ()), ('y', 'verified', ('x',))])
        self.assertEqual(self.run_where().stdout.strip(), 'nothing open')

    def test_unreadable_plan_line(self):
        self.write_plan('broken', [], raw='{not json')
        out = self.run_where().stdout
        self.assertIn('PLAN broken.json: unreadable (', out)
        self.assertIn('); check with plan.sh ls', out)
        self.assertEqual(out.count('PLAN broken.json:'), 1)

    def test_plan_line_shows_failed(self):
        self.worker('x', 't2', status='idle', fix={'round': 2, 'parked': True, 'history': []})
        self.write_plan('f', [('x', 'pending', ())])
        self.assertIn('PLAN f: 0/1 verified, 1 failed', self.run_where().stdout)

    def test_plan_lines_come_first_in_running(self):
        """A plan is what the lead acts on next: its line leads RUNNING, before workers and ledger."""
        self.worker('b', 't2', status='working')
        self.worker('w', 't3', status='working')
        self.write_ledger([{'id': 1, 'kind': 'running', 'text': 'bg', 'status': 'open', 'updated_at': 1}])
        self.write_plan('p', [('a', 'verified', ()), ('b', 'running', ('a',))])
        lines = self.run_where().stdout.splitlines()
        head = next(i for i, ln in enumerate(lines) if ln.startswith('RUNNING:'))
        self.assertIn('PLAN p: 1/2 verified, 1 running', lines[head])
        self.assertEqual(lines[head + 1].strip(), 'b, w')
        self.assertEqual(lines[head + 2].strip(), '#1 bg')

    def test_plan_lines_use_batched_git_lookups(self):
        """Four tasks: the plan must not run its own git per task (no merge-base, one head each)."""
        import shlex
        import shutil
        log = Path(self.tmp.name) / 'git.log'
        slugs = ('a', 'b', 'c', 'd')
        for slug in slugs:
            subprocess.run(['git', '-C', str(self.repo), 'branch', f'worktree/{slug}'],
                           check=True, env=self.env, capture_output=True)
            self.worker(slug, f't-{slug}', status='working')
        self.write_plan('p', [(slug, 'pending', ()) for slug in slugs])
        shim = f'printf "%s\\n" "$*" >> {shlex.quote(str(log))}\nexec {shlex.quote(shutil.which("git"))} "$@"\n'
        out = self.run_where(env=self.shim_env(git=shim)).stdout
        self.assertIn('PLAN p: 0/4 verified, 4 running', out)
        calls = log.read_text().splitlines()
        self.assertEqual([ln for ln in calls if 'merge-base' in ln], [], 'plan.py ran its own merge check')
        for slug in slugs:
            heads = [ln for ln in calls if f'refs/heads/worktree/{slug}' in ln]
            self.assertEqual(len(heads), 1, f'{slug}: {heads}')

    def test_plans_path_that_is_a_file_is_ignored(self):
        (self.plans / 'myproj').write_text('not a directory\n')
        self.assertEqual(self.run_where().stdout.strip(), 'nothing open')

    def test_parked_fix_loop_in_needs_you(self):
        wt = self.make_wt('loop', ahead=1)
        self.worker('loop', 't2', status='idle', wt=wt,
                    fix={'round': 4, 'parked': True, 'history': []})
        out = self.run_where().stdout
        self.assertIn('NEEDS YOU:', out)
        self.assertIn('fix loop parked: loop (4 rounds; revert or re-scope)', out)

    def test_merged_with_done_marker_lists_close_all(self):
        wt = self.make_wt('gone', ahead=1, merged=True)
        self.worker('gone', 't2', status='done', wt=wt)
        (self.root / 'done').mkdir(exist_ok=True)
        (self.root / 'done' / 'gone.json').write_text('{}')
        out = self.run_where().stdout
        self.assertIn('merged and clean: gone → /skill:close-all', out)
        self.assertNotIn('VERIFIED, WAITING FOR MERGE', out)
        self.assertNotIn('DONE, UNVERIFIED', out)

    def test_running_working(self):
        self.worker('run', 't2', status='working')
        out = self.run_where().stdout
        self.assertIn('RUNNING: run', out)

    def write_session(self, wt, lines, name='s1.jsonl'):
        """One Pi session file in the folder Pi would use for this cwd."""
        folder = Path(self.env['PI_SESSIONS_DIR']) / ('--' + str(wt).strip('/').replace('/', '-') + '--')
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_text(''.join(line + '\n' for line in lines))
        return path

    @staticmethod
    def agent_message(*names):
        """One assistant message carrying the given tool calls, written like Pi writes it."""
        content = [{'type': 'toolCall', 'name': name, 'id': f'c{i}'} for i, name in enumerate(names)]
        return json.dumps({'type': 'message', 'message': {'role': 'assistant', 'content': content}},
                          separators=(',', ':'))

    def test_running_line_counts_the_agents_its_session_launched(self):
        wt = self.make_wt('helpers', ahead=1)
        self.worker('helpers', 't2', status='working', wt=wt)
        self.write_session(wt, [
            self.agent_message('Agent', 'Agent'),
            'not json at all',  # a torn line never counts and never raises
            self.agent_message('read', 'Agent'),
        ])
        out = self.run_where().stdout
        self.assertIn('RUNNING: helpers · 3 helpers', out)

    def test_an_agent_call_after_the_first_two_megabytes_is_counted(self):
        wt = self.make_wt('big', ahead=1)
        self.worker('big', 't2', status='working', wt=wt)
        padding = [json.dumps({'type': 'message', 'message': {'role': 'user', 'content': 'x' * 4000}})
                   for _ in range(600)]
        self.assertGreater(sum(len(line) + 1 for line in padding), 2 * 1024 * 1024)
        self.write_session(wt, padding + [self.agent_message('Agent')])
        out = self.run_where().stdout
        self.assertIn('RUNNING: big · 1 helpers', out)

    def test_the_word_agent_in_a_message_is_not_an_agent_call(self):
        wt = self.make_wt('talk', ahead=1)
        self.worker('talk', 't2', status='working', wt=wt)
        text_only = json.dumps({'type': 'message', 'message': {
            'role': 'assistant', 'content': [{'type': 'text', 'text': 'Agent Agent'}]}})
        self.write_session(wt, [text_only])
        out = self.run_where().stdout
        self.assertIn('RUNNING: talk · 0 helpers', out)

    def test_no_session_dir_omits_the_helpers_suffix(self):
        wt = self.make_wt('nodir', ahead=1)
        self.worker('nodir', 't2', status='working', wt=wt)
        out = self.run_where().stdout
        self.assertIn('RUNNING: nodir', out)
        self.assertNotIn('helpers', out)

    def test_a_worker_with_no_agent_calls_reads_zero_helpers(self):
        wt = self.make_wt('solo', ahead=1)
        self.worker('solo', 't2', status='working', wt=wt)
        self.write_session(wt, [self.agent_message('read', 'bash')])
        out = self.run_where().stdout
        self.assertIn('RUNNING: solo · 0 helpers', out)

    def test_sessions_older_than_the_spawn_are_not_counted(self):
        wt = self.make_wt('old', ahead=1)
        self.worker('old', 't2', status='working', wt=wt)
        state = json.loads((self.root / 'old.json').read_text())
        state['spawnedAt'] = '2026-01-02T00:00:00Z'
        (self.root / 'old.json').write_text(json.dumps(state))
        path = self.write_session(wt, [self.agent_message('Agent')], name='s0.jsonl')
        os.utime(path, (1000000000, 1000000000))  # 2001: before the worker existed
        self.write_session(wt, [self.agent_message('Agent', 'Agent')], name='s1.jsonl')
        out = self.run_where().stdout
        self.assertIn('RUNNING: old · 2 helpers', out)

    def test_done_worker_line_carries_the_helper_count_too(self):
        wt = self.make_wt('fin', ahead=1)
        self.worker('fin', 't2', status='done', wt=wt)
        self.write_done('fin')
        self.write_verify('fin', head=self.branch_head('fin'))
        self.write_session(wt, [self.agent_message('Agent')])
        out = self.run_where().stdout
        self.assertIn('fin (1 ahead, 0m) · 1 helpers', out)

    def test_running_header_ledger_item_only(self):
        self.write_ledger([{'id': 7, 'kind': 'running', 'text': 'bg task', 'status': 'open', 'updated_at': 1}])
        out = self.run_where().stdout
        self.assertTrue(any(ln.startswith('RUNNING: #') for ln in out.splitlines()))

    def test_running_cap_shows_three_ledger_items_without_overflow(self):
        self.write_ledger([{'id': i, 'kind': 'running', 'text': f'bg{i}', 'status': 'open', 'updated_at': 1}
                           for i in (1, 2, 3)], next_id=4)
        out = self.run_where().stdout
        self.assertEqual(sum('bg' in ln for ln in out.splitlines()), 3)
        self.assertNotIn('more', out)

    def test_section_budgets_oldest_needs_first(self):
        needs = [
            {'id': i, 'kind': 'need', 'text': f'q{i}', 'status': 'open',
             'asked_at': i * 10, 'updated_at': i}
            for i in range(1, 11)
        ]
        extras = [
            {'id': 11, 'kind': 'running', 'text': 'r1', 'status': 'open', 'updated_at': 1},
            {'id': 12, 'kind': 'running', 'text': 'r2', 'status': 'open', 'updated_at': 1},
            {'id': 21, 'kind': 'parked', 'text': 'p1', 'status': 'open', 'updated_at': 1},
            {'id': 22, 'kind': 'parked', 'text': 'p2', 'status': 'open', 'updated_at': 1},
        ]
        extras += [{'id': 30 + i, 'kind': 'decided', 'text': f'd{i}', 'status': 'open', 'updated_at': i}
                   for i in range(1, 4)]
        self.write_ledger(needs + extras, next_id=40)
        self.worker('e1', 't2', status='error')
        self.worker('e2', 't3', status='error')
        proc = self.run_where('--max-lines', '15')
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        self.assertLessEqual(len(lines), 15)
        for hdr in ('NEEDS YOU:', 'RUNNING:', 'PARKED:', 'DECIDED FOR YOU:'):
            self.assertTrue(any(ln.startswith(hdr) for ln in lines), hdr)
        need_lines = [ln for ln in lines if '#1 q1' in ln or '#2 q2' in ln or '#3 q3' in ln]
        self.assertTrue(need_lines)
        self.assertIn('#1 q1', proc.stdout)
        self.assertNotIn('#10 q10', proc.stdout)
        self.assertTrue(any('more' in ln for ln in lines))

    def test_corrupt_ledger_first_line(self):
        (self.ledger / 'myproj.json').write_text('{not json')
        self.worker('w', 't2', status='working')
        proc = self.run_where()
        lines = proc.stdout.splitlines()
        self.assertTrue(lines[0].startswith('ledger unreadable:'))
        self.assertIn('RUNNING: w', proc.stdout)

    def test_stale_suppressed_by_newer_answered_item(self):
        self.write_ledger([
            {'id': 1, 'kind': 'running', 'text': 'old', 'status': 'open', 'updated_at': 10, 'asked_at': 10},
            {'id': 2, 'kind': 'need', 'text': 'answered', 'status': 'answered', 'updated_at': 5000, 'asked_at': 1},
        ])
        self.worker('w', 't2', status='idle')
        (self.root / 'inbox').mkdir(exist_ok=True)
        (self.root / 'inbox' / 'w.jsonl').write_text(json.dumps(
            {'ts': 100, 'slug': 'w', 'kind': 'done', 'msg': 'x'}) + '\n')
        self.assertNotIn('ledger may be behind', self.run_where().stdout)

    def test_stale_when_inbox_newer_than_open_only(self):
        self.write_ledger([
            {'id': 1, 'kind': 'running', 'text': 'old', 'status': 'open', 'updated_at': 10, 'asked_at': 10},
            {'id': 2, 'kind': 'need', 'text': 'answered', 'status': 'answered', 'updated_at': 5, 'asked_at': 1},
        ])
        self.worker('w', 't2', status='idle')
        (self.root / 'inbox').mkdir(exist_ok=True)
        (self.root / 'inbox' / 'w.jsonl').write_text(json.dumps(
            {'ts': 9999, 'slug': 'w', 'kind': 'done', 'msg': 'x'}) + '\n')
        self.assertIn('ledger may be behind', self.run_where().stdout)

    def test_parked_and_decided(self):
        self.write_ledger([
            {'id': 1, 'kind': 'parked', 'text': 'wait on api', 'revive': 'key arrives',
             'status': 'open', 'updated_at': 1},
            {'id': 2, 'kind': 'decided', 'text': 'use postgres', 'status': 'open', 'updated_at': 2},
        ])
        out = self.run_where().stdout
        self.assertIn('PARKED:', out)
        self.assertIn('#1 wait on api (revive: key arrives)', out)
        self.assertIn('DECIDED FOR YOU:', out)
        self.assertIn('#2 use postgres', out)

    def test_stale_hint(self):
        self.write_ledger([{'id': 1, 'kind': 'running', 'text': 'old', 'status': 'open',
                            'updated_at': 10, 'asked_at': 10}])
        self.worker('w', 't2', status='idle')
        (self.root / 'inbox').mkdir(exist_ok=True)
        (self.root / 'inbox' / 'w.jsonl').write_text(json.dumps(
            {'ts': 9999, 'slug': 'w', 'kind': 'done', 'msg': 'x'}) + '\n')
        out = self.run_where().stdout
        self.assertIn('ledger may be behind', out)

    def test_max_lines_needs_you_preserved(self):
        needs = [{'id': i, 'kind': 'need', 'text': f'q{i}', 'status': 'open', 'updated_at': i}
                 for i in range(1, 6)]
        self.write_ledger(needs)
        extras = []
        for i in range(8):
            extras.append({'id': i + 10, 'kind': 'parked', 'text': f'p{i}', 'status': 'open', 'updated_at': 1})
        for i in range(8):
            extras.append({'id': i + 20, 'kind': 'decided', 'text': f'd{i}', 'status': 'open', 'updated_at': 1})
        self.write_ledger(needs + extras, next_id=40)
        proc = self.run_where('--max-lines', '15')
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        self.assertLessEqual(len(lines), 15)
        self.assertTrue(any(ln.startswith('NEEDS YOU:') for ln in lines))
        for i in range(1, 6):
            self.assertTrue(any(f'#${i} q{i}' in ln or f'#{i} q{i}' in ln for ln in lines), i)
        self.assertTrue(any('more, run ledger.sh render' in ln for ln in lines))

    def test_project_filter(self):
        other = Path(self.tmp.name) / 'otherproj'
        other.mkdir()
        subprocess.run(['git', '-C', str(other), 'init', '-q'], check=True, env=self.env)
        self.worker('mine', 't2', status='working', repo=str(self.repo))
        self.worker('theirs', 't3', status='working', repo=str(other), lead_cwd=str(other))
        out = self.run_where('--project', 'myproj').stdout
        self.assertIn('RUNNING: mine', out)
        self.assertNotIn('theirs', out)

    def test_section_order(self):
        wt = self.make_wt('r', ahead=1)
        self.write_ledger([
            {'id': 1, 'kind': 'need', 'text': 'n', 'status': 'open', 'updated_at': 1},
            {'id': 2, 'kind': 'running', 'text': 'task', 'status': 'open', 'updated_at': 1},
            {'id': 3, 'kind': 'parked', 'text': 'p', 'status': 'open', 'updated_at': 1},
            {'id': 4, 'kind': 'decided', 'text': 'd', 'status': 'open', 'updated_at': 1},
        ])
        self.worker('r', 't2', status='working', wt=wt)
        (self.root / 'done').mkdir(exist_ok=True)
        (self.root / 'done' / 'r.json').write_text('{}')
        out = self.run_where().stdout
        idx = {k: out.index(k) for k in ('NEEDS YOU', 'DONE, UNVERIFIED', 'RUNNING', 'PARKED', 'DECIDED FOR YOU')}
        self.assertLess(idx['NEEDS YOU'], idx['DONE, UNVERIFIED'])
        self.assertLess(idx['DONE, UNVERIFIED'], idx['RUNNING'])
        self.assertLess(idx['RUNNING'], idx['PARKED'])
        self.assertLess(idx['PARKED'], idx['DECIDED FOR YOU'])

    def test_idle_no_report(self):
        wt = self.make_wt('idlew', ahead=2)
        self.worker('idlew', 't2', status='idle', wt=wt)
        out = self.run_where().stdout
        self.assertIn('idlew (idle, no report)', out)

    def test_closed_worker_ignored(self):
        """Branch deleted and no live terminal: no output for that worker."""
        (self.root / 'oldw.json').write_text(json.dumps({
            'slug': 'oldw', 'terminal': 't9', 'worktreePath': '/gone/wt',
            'repoRoot': str(self.repo), 'base': 'master',
            'lead': {'terminal': LEAD, 'cwd': str(self.repo)}}))
        out = self.run_where().stdout.strip()
        self.assertEqual(out, 'nothing open')
        self.assertNotIn('oldw', out)

    def test_merged_branch_live_terminal_still_running(self):
        wt = self.make_wt('mrun', ahead=1, merged=True)
        self.worker('mrun', 't2', status='working', wt=wt)
        out = self.run_where().stdout
        self.assertIn('RUNNING: mrun', out)

    def test_exited_without_report_collapsed(self):
        wt = self.make_wt('exw', ahead=2)
        self.worker('exw', 't2', status='idle', wt=wt)
        del self.terms['t2']
        self.flush_hc()
        out = self.run_where().stdout
        self.assertIn('exited without a report: exw', out)

    def test_error_workers_collapsed(self):
        self.worker('e1', 't2', status='error')
        self.worker('e2', 't3', status='error')
        out = self.run_where().stdout
        self.assertIn('worker error: e1, e2', out)
        self.assertNotIn('e1 (error)', out)

    def test_join_uses_comma_space(self):
        self.worker('a', 't2', status='working')
        self.worker('b', 't3', status='working')
        out = self.run_where().stdout
        self.assertIn('RUNNING: a, b', out)

    def test_ready_omitted_when_zero_ahead(self):
        wt = self.make_wt('zship', ahead=0)
        self.worker('zship', 't2', status='done', wt=wt)
        (self.root / 'done').mkdir(exist_ok=True)
        (self.root / 'done' / 'zship.json').write_text('{}')
        out = self.run_where().stdout
        self.assertNotIn('VERIFIED, WAITING FOR MERGE', out)
        self.assertNotIn('DONE, UNVERIFIED', out)

    def test_many_regs_no_branches_fast_nothing_open(self):
        import time
        for i in range(60):
            slug = f'r{i}'
            (self.root / f'{slug}.json').write_text(json.dumps({
                'slug': slug, 'terminal': f'tx{i}', 'worktreePath': '/gone/wt',
                'repoRoot': str(self.repo), 'base': 'master',
                'lead': {'terminal': LEAD, 'cwd': str(self.repo)}}))
        t0 = time.monotonic()
        proc = self.run_where()
        elapsed = time.monotonic() - t0
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout.strip(), 'nothing open')
        self.assertLess(elapsed, 2.0, f'took {elapsed:.2f}s')

    def test_line_cap_many_needs_and_workers(self):
        needs = [{'id': i, 'kind': 'need', 'text': f'q{i}', 'status': 'open', 'updated_at': i}
                 for i in range(1, 13)]
        extras = [
            {'id': 20 + i, 'kind': 'parked', 'text': f'park{i}', 'status': 'open', 'updated_at': 1}
            for i in range(8)
        ]
        extras += [
            {'id': 40 + i, 'kind': 'decided', 'text': f'dec{i}', 'status': 'open', 'updated_at': 1}
            for i in range(8)
        ]
        self.write_ledger(needs + extras, next_id=60)
        for i in range(4):
            slug = f'w{i}'
            wt = self.make_wt(slug, ahead=1)
            self.worker(slug, f't{3 + i}', status='working', wt=wt)
        proc = self.run_where('--max-lines', '15')
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        self.assertLessEqual(len(lines), 15)
        self.assertTrue(any('more, run ledger.sh render' in ln for ln in lines))

    def test_verified_unmerged_over_threshold_is_flagged_at_top(self):
        for addr, slug, age_s in (('t2', 'old', 7 * 3600), ('t3', 'recent', 2 * 3600)):
            wt = self.make_wt(slug, ahead=1)
            self.worker(slug, addr, status='done', wt=wt)
            self.write_done(slug, age_s=age_s)
            self.write_verify(slug, head=self.branch_head(slug))
        lines = [ln for ln in self.run_where().stdout.splitlines() if ln.strip()]
        self.assertEqual(lines[0], 'Verified, unmerged > 6 h: old 7h')
        self.assertNotIn('recent', lines[0])

    def test_unmerged_threshold_env_and_format(self):
        wt = self.make_wt('ancient', ahead=1)
        self.worker('ancient', 't2', status='done', wt=wt)
        self.write_done('ancient', age_s=30 * 3600)
        self.write_verify('ancient', head=self.branch_head('ancient'))
        env = dict(self.env, LEAD_UNMERGED_HOURS='24')
        lines = [ln for ln in self.run_where(env=env).stdout.splitlines() if ln.strip()]
        self.assertEqual(lines[0], 'Verified, unmerged > 24 h: ancient 30h')
        quiet = dict(self.env, LEAD_UNMERGED_HOURS='48')
        self.assertNotIn('Verified, unmerged', self.run_where(env=quiet).stdout)
        where = load_where()
        with unittest.mock.patch.dict(os.environ, {'LEAD_UNMERGED_HOURS': 'nope'}):
            self.assertEqual(where.unmerged_hours(), 6.0)
        with unittest.mock.patch.dict(os.environ, {'LEAD_UNMERGED_HOURS': '0'}):
            self.assertEqual(where.unmerged_hours(), 6.0)

    def test_old_unverified_and_merged_workers_are_not_flagged(self):
        wt = self.make_wt('unver', ahead=1)
        self.worker('unver', 't2', status='done', wt=wt)
        self.write_done('unver', age_s=10 * 3600)
        merged = self.make_wt('done-merged', ahead=1, merged=True)
        self.worker('done-merged', 't3', status='done', wt=merged)
        self.write_done('done-merged', age_s=10 * 3600)
        self.write_verify('done-merged', head=self.branch_head('done-merged'))
        out = self.run_where().stdout
        self.assertNotIn('Verified, unmerged', out)

    def test_merged_and_clean_is_its_own_line(self):
        self.finished_worker('vf', 't2')
        wt = self.make_wt('mc', ahead=1, merged=True)
        base_sha = subprocess.run(['git', '-C', str(self.repo), 'rev-parse', 'HEAD^1'],
                                  capture_output=True, text=True, env=self.env,
                                  check=True).stdout.strip()
        self.worker('mc', 't3', status='idle', wt=wt, base_sha=base_sha)
        lines = [ln for ln in self.run_where().stdout.splitlines() if ln.strip()]
        self.assertIn('VERIFIED, WAITING FOR MERGE: vf (1 ahead, 0m)', lines)
        self.assertIn('merged and clean: mc → /skill:close-all', lines)

    def test_merged_and_clean_is_never_dropped_first(self):
        """A tight budget drops the section before the one close-all call."""
        self.finished_worker('vf', 't2')
        wt = self.make_wt('mc', ahead=1, merged=True)
        base_sha = subprocess.run(['git', '-C', str(self.repo), 'rev-parse', 'HEAD^1'],
                                  capture_output=True, text=True, env=self.env,
                                  check=True).stdout.strip()
        self.worker('mc', 't3', status='idle', wt=wt, base_sha=base_sha)
        lines = [ln for ln in self.run_where('--max-lines', '6').stdout.splitlines() if ln.strip()]
        self.assertIn('merged and clean: mc → /skill:close-all', lines)
        self.assertFalse([ln for ln in lines if ln.startswith('VERIFIED, WAITING FOR MERGE:')])

    def test_three_verified_workers_share_one_line(self):
        for i, slug in enumerate(('a', 'b', 'c')):
            self.finished_worker(slug, f't{2 + i}')
        out = self.run_where().stdout
        self.assertIn(
            'VERIFIED, WAITING FOR MERGE: a (1 ahead, 0m), b (1 ahead, 0m), c (1 ahead, 0m)', out)
        self.assertEqual(len([ln for ln in out.splitlines() if ln.startswith('VERIFIED, WAITING FOR MERGE:')]), 1)
        self.assertNotIn('more', out)

    def test_verified_and_unverified_share_the_ready_budget(self):
        for i, slug in enumerate(('v1', 'v2', 'v3', 'v4')):
            self.finished_worker(slug, f't{2 + i}')
        for i, slug in enumerate(('u1', 'u2', 'u3')):
            self.finished_worker(slug, f't{6 + i}', verified=False)
        lines = [ln for ln in self.run_where('--max-lines', '7').stdout.splitlines() if ln.strip()]
        self.assertEqual(lines, [
            'VERIFIED, WAITING FOR MERGE: v1 (1 ahead, 0m), v2 (1 ahead, 0m),'
            ' v3 (1 ahead, 0m), v4 (1 ahead, 0m)',
            '+3 more, run where.sh --max-lines 40',
        ])

    def test_many_finished_workers_keep_one_overflow_note(self):
        for i, slug in enumerate(('v1', 'v2', 'v3', 'v4')):
            self.finished_worker(slug, f't{2 + i}')
        for i, slug in enumerate(('u1', 'u2', 'u3')):
            self.finished_worker(slug, f't{6 + i}', verified=False)
        lines = [ln for ln in self.run_where('--max-lines', '5').stdout.splitlines() if ln.strip()]
        self.assertLessEqual(len(lines), 5)
        self.assertEqual([ln for ln in lines if 'more' in ln], ['+7 more, run where.sh --max-lines 40'])

    def test_max_lines_three_verified_and_unverified(self):
        self.finished_worker('vf', 't2')
        self.finished_worker('un', 't3', verified=False)
        lines = [ln for ln in self.run_where('--max-lines', '3').stdout.splitlines() if ln.strip()]
        self.assertLessEqual(len(lines), 3)
        self.assertEqual([ln for ln in lines if 'more' in ln], ['+2 more, run where.sh --max-lines 40'])

    def test_tail_cut_folds_into_one_note(self):
        """A view over its budget loses lines from the tail, not a second ``+N more`` note."""
        for i, slug in enumerate(('v1', 'v2', 'v3')):
            self.finished_worker(slug, f't{2 + i}')
        self.finished_worker('u1', 't5', verified=False)
        wt = self.make_wt('mc', ahead=1, merged=True)
        base_sha = subprocess.run(['git', '-C', str(self.repo), 'rev-parse', 'HEAD^1'],
                                  capture_output=True, text=True, env=self.env,
                                  check=True).stdout.strip()
        self.worker('mc', 't6', status='idle', wt=wt, base_sha=base_sha)
        items = [{'id': i, 'kind': 'need', 'text': f'q{i}', 'status': 'open',
                  'asked_at': i, 'updated_at': i} for i in range(1, 13)]
        items += [{'id': 20 + i, 'kind': 'parked', 'text': f'p{i}', 'status': 'open', 'updated_at': 1}
                  for i in range(3)]
        items += [{'id': 30 + i, 'kind': 'running', 'text': f'r{i}', 'status': 'open', 'updated_at': 1}
                  for i in range(4)]
        items.append({'id': 40, 'kind': 'decided', 'text': 'd', 'status': 'open', 'updated_at': 1})
        self.write_ledger(items, next_id=50)
        env = self.shim_env(previewctl='echo "myproj one"\necho "myproj two"\n')
        lines = [ln for ln in self.run_where(env=env).stdout.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 15)
        self.assertEqual([ln for ln in lines if 'more, run' in ln], [lines[-1]])

    def test_verified_dirty_worker_says_dirty(self):
        wt = self.make_wt('vd', ahead=1, dirty=True)
        self.worker('vd', 't2', status='done', wt=wt)
        self.write_done('vd', age_s=0)
        self.write_verify('vd', head=self.branch_head('vd'))
        self.assertIn('VERIFIED, WAITING FOR MERGE: vd (1 ahead, dirty, 0m)', self.run_where().stdout)

    def test_worker_without_base_sha_needs_a_done_marker(self):
        """A state file from before ``baseSha``: only the done marker says the branch is finished."""
        wt = self.make_wt('leg', ahead=1, merged=True)
        self.worker('leg', 't2', status='idle', wt=wt)
        self.assertNotIn('close-all', self.run_where().stdout)
        self.write_done('leg', age_s=0)
        self.assertIn('merged and clean: leg → /skill:close-all', self.run_where().stdout)

    def test_unknown_head_is_unverified_never_a_verify_call(self):
        ok, entry = load_where().finished_entry(self.root, 'unk', '', 3, 0, '1h')
        self.assertFalse(ok)
        self.assertEqual(entry, 'unk (head unknown, 1h)')

    def test_finished_entry_verified_and_unverified(self):
        where = load_where()
        head = 'a' * 40
        self.write_verify('ok', head=head)
        self.assertEqual(where.finished_entry(self.root, 'ok', head, 2, 1, ''),
                         (True, 'ok (2 ahead, dirty)'))
        self.assertEqual(where.finished_entry(self.root, 'nover', 'b' * 40, 1, 0, '5m'),
                         (False, 'nover (not verified, 5m)'))

    def test_preview_sits_next_to_the_finished_sections(self):
        self.finished_worker('vf', 't2')
        self.worker('run', 't3', status='working')
        env = self.shim_env(previewctl='echo "myproj https://myproj.tail.ts.net"\n')
        lines = [ln for ln in self.run_where(env=env).stdout.splitlines() if ln.strip()]
        preview = lines.index('preview: myproj https://myproj.tail.ts.net')
        self.assertLess(lines.index('VERIFIED, WAITING FOR MERGE: vf (1 ahead, 0m)'), preview)
        self.assertLess(preview, next(i for i, ln in enumerate(lines) if ln.startswith('RUNNING:')))


class HelpersActiveTests(unittest.TestCase):
    """A Pi worker shows done between turns while its background subagents still run."""

    def test_recent_subagent_output_counts_as_working(self):
        import importlib.util, time
        script = HERE.parent / "lib" / "where.py"
        spec = importlib.util.spec_from_file_location("where_mod", script)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        prior = os.environ.get("PI_SUBAGENTS_TMP")
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["PI_SUBAGENTS_TMP"] = tmp
            try:
                wt = "/home/x/.herdr/worktrees/repo/slug"
                self.assertFalse(mod.helpers_active(wt))
                tasks = Path(tmp) / "home-x-.herdr-worktrees-repo-slug" / "sess" / "tasks"
                tasks.mkdir(parents=True)
                out = tasks / "a.output"
                out.write_text("x")
                self.assertTrue(mod.helpers_active(wt))
                old = time.time() - 600
                os.utime(out, (old, old))
                self.assertFalse(mod.helpers_active(wt))
                self.assertFalse(mod.helpers_active(""))
            finally:
                if prior is None:
                    os.environ.pop("PI_SUBAGENTS_TMP", None)
                else:
                    os.environ["PI_SUBAGENTS_TMP"] = prior


if __name__ == '__main__':
    unittest.main()
