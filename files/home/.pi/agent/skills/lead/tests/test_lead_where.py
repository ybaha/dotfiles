"""Tests for where.sh (lead catch-up view).

Run: cd tests && timeout 120 python3 -m unittest -v test_lead_where
"""
import _isolate  # noqa: F401  (first: sets PI_LEAD_TEST and temp state dirs)
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / 'scripts'
FAKE_HC_BIN = HERE / 'bin'
LEAD = 't1'


class WhereTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'state'
        self.root.mkdir()
        self.ledger = Path(self.tmp.name) / 'ledger'
        self.ledger.mkdir()
        self.fake = Path(self.tmp.name) / 'fake'
        self.fake.mkdir()
        self.repo = Path(self.tmp.name) / 'myproj'
        self.repo.mkdir()
        self.env = {
            **os.environ,
            'FAKE_HC_DIR': str(self.fake),
            'WORKTREE_WATCHERS_DIR': str(self.root),
            'LEDGER_DIR': str(self.ledger),
            'HC_TERMINAL_ID': LEAD,
            'PATH': f'{FAKE_HC_BIN}:{os.environ["PATH"]}',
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

    def worker(self, slug, addr, status='idle', wt=None, lead_terminal=LEAD, lead_cwd=None, repo=None):
        lead_cwd = lead_cwd or str(self.repo)
        repo = repo or str(self.repo)
        self.terms[addr] = {'name': slug, 'status': status, 'state': 'live', 'status_ms': 0}
        (self.root / f'{slug}.json').write_text(json.dumps({
            'slug': slug, 'terminal': addr, 'worktreePath': str(wt) if wt else None,
            'repoRoot': repo, 'base': 'master',
            'lead': {'terminal': lead_terminal, 'cwd': lead_cwd}}))
        self.flush_hc()

    def write_ledger(self, items, project='myproj', next_id=None):
        doc = {
            'project': project,
            'next_id': next_id or (max((i['id'] for i in items), default=0) + 1),
            'updated_at': 100,
            'items': items,
        }
        (self.ledger / f'{project}.json').write_text(json.dumps(doc))

    def run_where(self, *args, cwd=None):
        return subprocess.run([str(SCRIPTS / 'where.sh'), *args],
                              capture_output=True, text=True, env=self.env,
                              cwd=cwd or str(self.repo), timeout=60)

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

    def test_ready_to_ship_done_marker_unmerged(self):
        wt = self.make_wt('ship', ahead=2)
        self.worker('ship', 't2', status='done', wt=wt)
        (self.root / 'done').mkdir(exist_ok=True)
        (self.root / 'done' / 'ship.json').write_text('{}')
        out = self.run_where().stdout
        self.assertIn('READY TO SHIP: ship (2 ahead)', out)

    def test_ready_omitted_when_merged(self):
        wt = self.make_wt('gone', ahead=1, merged=True)
        self.worker('gone', 't2', status='done', wt=wt)
        (self.root / 'done').mkdir(exist_ok=True)
        (self.root / 'done' / 'gone.json').write_text('{}')
        self.assertEqual(self.run_where().stdout.strip(), 'nothing open')

    def test_running_working(self):
        self.worker('run', 't2', status='working')
        out = self.run_where().stdout
        self.assertIn('RUNNING: run', out)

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
        idx = {k: out.index(k) for k in ('NEEDS YOU', 'READY TO SHIP', 'RUNNING', 'PARKED', 'DECIDED FOR YOU')}
        self.assertLess(idx['NEEDS YOU'], idx['READY TO SHIP'])
        self.assertLess(idx['READY TO SHIP'], idx['RUNNING'])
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
        self.assertNotIn('READY TO SHIP', out)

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
