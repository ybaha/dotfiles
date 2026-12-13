"""Typed inbox events (events.py), the v1 JSON Schema, and report.sh end to end.

Run: cd tests && timeout 120 python3 -m unittest test_lead_events -v
Temp state dir (WORKTREE_WATCHERS_DIR) and ledger dir (LEDGER_DIR); never touches real terminals.
"""
import _isolate  # noqa: F401  (first: sets PI_LEAD_TEST and temp state dirs)
import dataclasses
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIB = HERE.parent / 'lib'
SCRIPTS = HERE.parent / 'scripts'
SCHEMA = HERE.parent / 'schemas' / 'inbox-event.v1.json'
sys.path.insert(0, str(LIB))
import events  # noqa: E402
import report  # noqa: E402
import verify  # noqa: E402


def good(**over):
    raw = events.draft('api', 'done', 'shipped the api', lead='t1', group='g1', sha='a' * 40, ahead=2, dirty=0)
    raw.update(over)
    return raw


class ValidateTests(unittest.TestCase):
    def test_good_done(self):
        event = events.validate(good())
        self.assertIs(event.kind, events.Kind.DONE)
        self.assertEqual(events.to_dict(event), {**good(), 'id': event.id, 'ts': event.ts})
        with self.assertRaises(dataclasses.FrozenInstanceError):
            event.summary = 'x'  # type: ignore[misc]

    def test_good_need(self):
        event = events.validate(good(kind='need', question='Which db?', rec='sqlite',
                                     options=['sqlite', 'pg'], only_you=True))
        self.assertEqual(event.options, ('sqlite', 'pg'))
        self.assertTrue(event.only_you)

    def assertRejected(self, raw, fragment):
        with self.assertRaises(events.EventError) as ctx:
            events.validate(raw)
        self.assertIn(fragment, str(ctx.exception))

    def test_rejects(self):
        cases = [
            (good(extra=1), 'unknown field(s): extra'),
            ({k: v for k, v in good().items() if k != 'group'}, 'missing field(s): group'),
            (good(v=2), 'v must be 1'),
            (good(v=True), 'v must be 1'),
            (good(kind='blocked'), 'kind must be one of'),
            (good(source='lead'), 'source must be one of'),
            (good(summary='x' * 201), 'summary is 201 chars, max 200; shorten it'),
            (good(summary='two\nlines'), 'one line'),
            (good(summary='  '), 'summary is empty'),
            (good(summary=None), 'summary is required'),
            (good(ahead=-1), 'ahead must be an integer'),
            (good(dirty=True), 'dirty must be an integer'),
            (good(ts='now'), 'ts must be unix seconds'),
            (good(next='yes'), 'next must be true or false'),
            (good(sha='XYZ'), 'sha must be'),
            (good(slug='Bad_Slug'), 'slug must be kebab-case'),
            (good(group='Has Space'), 'group must be'),
            (good(id='not-a-uuid'), 'id must be'),
            (good(rec='x'), 'only for need'),
            (good(kind='need', question='q?', rec=None), 'need requires --rec'),
            (good(kind='need', question=None, rec='r'), 'need requires a question'),
            (good(kind='need', question='q' * 301, rec='r'), 'question is 301 chars, max 300'),
            (good(kind='need', question='q?', rec='r' * 121), 'rec is 121 chars, max 120'),
            (good(kind='need', question='q?', rec='r', options=['a'] * 5), '5 options, max 4'),
            (good(kind='need', question='q?', rec='r', options=['o' * 61]), 'option is 61 chars, max 60'),
            ('not an object', 'JSON object'),
            (good(sha='a' * 40 + '\n'), 'sha must be'),
            (good(lead='t1\n'), 'lead must be'),
            (good(summary='bad \udcff byte'), 'not valid UTF-8'),
        ]
        for raw, fragment in cases:
            with self.subTest(fragment=fragment):
                self.assertRejected(raw, fragment)

    def test_length_counts_code_points_like_the_extension(self):
        events.validate(good(summary='🚀' * 200))
        self.assertRejected(good(summary='🚀' * 201), 'summary is 201 chars, max 200')

    def test_legacy_lines_readable_but_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'inbox').mkdir()
            lines = [
                {'ts': 10, 'slug': 'api', 'kind': 'blocked', 'msg': 'worker t2 blocked'},
                {'ts': 11, 'slug': 'api', 'kind': 'nudged', 'msg': 'n'},
                {'ts': 12, 'slug': 'api', 'kind': 'weird'},
                events.to_dict(events.validate(good())),
            ]
            (root / 'inbox' / 'api.jsonl').write_text(
                '\n'.join(json.dumps(x) for x in lines) + '\nnot json\n')
            read = events.read_inbox(root, 'api')
        self.assertEqual([(e['kind'], e['legacy']) for e in read],
                         [('stalled', True), ('progress', True), ('done', False)])
        self.assertEqual(read[0]['summary'], 'worker t2 blocked')

    def test_submit_rejects_to_side_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(events.EventError):
                events.submit(root, good(summary='x' * 300))
            self.assertFalse((root / 'inbox' / 'api.jsonl').exists())
            rejected = [json.loads(x) for x in (root / 'inbox' / '_rejected.jsonl').read_text().splitlines()]
            self.assertEqual(len(rejected), 1)
            self.assertIn('max 200', rejected[0]['reason'])
            events.submit(root, good())
            self.assertEqual(len((root / 'inbox' / 'api.jsonl').read_text().splitlines()), 1)


class SchemaAgreementTests(unittest.TestCase):
    """events.py and schemas/inbox-event.v1.json must describe the same event."""

    def setUp(self):
        self.schema = json.loads(SCHEMA.read_text())
        self.props = self.schema['properties']

    def test_fields(self):
        self.assertEqual(list(self.props), list(events.FIELDS))
        self.assertEqual(self.schema['required'], list(events.FIELDS))
        self.assertFalse(self.schema['additionalProperties'])

    def test_enums(self):
        self.assertEqual(self.props['kind']['enum'], [k.value for k in events.Kind])
        self.assertEqual(self.props['source']['enum'], [s.value for s in events.Source])
        self.assertEqual(self.props['v']['const'], events.VERSION)

    def test_text_patterns_reject_blank_and_control(self):
        import re
        for name in ('summary', 'question', 'rec'):
            pattern = self.props[name]['pattern']
            self.assertTrue(re.fullmatch(pattern, 'a b'), name)
            for bad in ('', '   ', 'x\ny', 'del\x7f'):
                self.assertIsNone(re.fullmatch(pattern, bad), (name, bad))
        self.assertIsNone(re.fullmatch(self.props['options']['items']['pattern'], ' '))

    def test_limits(self):
        p = self.props
        self.assertEqual(p['summary']['maxLength'], events.LIMITS['summary'])
        self.assertEqual(p['question']['maxLength'], events.LIMITS['question'])
        self.assertEqual(p['rec']['maxLength'], events.LIMITS['rec'])
        self.assertEqual(p['options']['maxItems'], events.LIMITS['options'])
        self.assertEqual(p['options']['items']['maxLength'], events.LIMITS['option'])
        self.assertEqual(p['slug']['maxLength'], events.LIMITS['slug'])
        self.assertEqual(p['group']['maxLength'], events.LIMITS['group'])
        self.assertEqual(p['lead']['maxLength'], events.LIMITS['lead'])
        self.assertEqual(p['slug']['pattern'], events.SLUG_RE.pattern)
        self.assertEqual(p['group']['pattern'], events.GROUP_RE.pattern)
        self.assertEqual(p['sha']['pattern'], events.SHA_RE.pattern)
        self.assertEqual(p['id']['pattern'], events.UUID_RE.pattern)


class WrapperTimeoutTests(unittest.TestCase):
    def test_wrapper_covers_a_rerun_pass(self):
        os.environ.pop('LEAD_VERIFY_TIMEOUT', None)
        self.assertEqual(report.wrapper_timeout(),
                         report.RERUN_PASSES * verify.DEFAULT_TIMEOUT + report.WRAPPER_GRACE)
        os.environ['LEAD_VERIFY_TIMEOUT'] = '1800.5'
        self.addCleanup(os.environ.pop, 'LEAD_VERIFY_TIMEOUT', None)
        self.assertEqual(report.wrapper_timeout(), 3661)  # ceil(2 x 1800.5 + 60)


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / 'state'
        self.root.mkdir()
        self.ledger_dir = base / 'ledger'
        self.ledger_dir.mkdir()
        self.wt = base / 'wt'
        git = ['git', '-c', 'user.name=t', '-c', 'user.email=t@t']
        subprocess.run([*git, 'init', '-q', '-b', 'master', str(self.wt)], check=True)
        subprocess.run([*git, '-C', str(self.wt), 'commit', '-q', '--allow-empty', '-m', 'c'], check=True)
        (self.wt / 'sub').mkdir()
        self.env = dict(os.environ, WORKTREE_WATCHERS_DIR=str(self.root), LEDGER_DIR=str(self.ledger_dir))
        self.env.pop('LEDGER_PROJECT', None)
        self.write_state('api', group='g1')
        (self.ledger_dir / 'proj.json').write_text(json.dumps({'project': 'proj', 'next_id': 1, 'items': []}))

    def write_state(self, slug, group=None, wt=None, lead='t1'):
        (self.root / f'{slug}.json').write_text(json.dumps({
            'slug': slug, 'terminal': 't9', 'worktreePath': str(wt or self.wt), 'base': 'master',
            'repoRoot': '/x/proj', 'lead': {'terminal': lead, 'cwd': '/x'}, 'group': group, 'next': False,
            'ledgerProject': 'proj'}))

    def report(self, *args, cwd=None, script='report.sh'):
        return subprocess.run([str(SCRIPTS / script), *args], cwd=cwd or self.wt / 'sub', env=self.env,
                              capture_output=True, text=True, timeout=60)

    def inbox(self):
        return events.read_inbox(self.root, 'api')

    def ledger(self, *args):
        out = subprocess.run([sys.executable, str(LIB / 'ledger.py'), '--project', 'proj', *args],
                             env=self.env, capture_output=True, text=True, check=True, timeout=30)
        return out.stdout

    def ledger_items(self):
        return json.loads(self.ledger('ls', '--json'))

    def test_help_is_short(self):
        out = self.report('--help')
        self.assertEqual(out.returncode, 0)
        self.assertLessEqual(len(out.stdout.strip().splitlines()), 8)

    def test_done_auto_detects_slug_and_resolves_running(self):
        self.ledger('add', 'running', 'worker api running', '--ref', 'api')
        out = self.report('done', 'shipped the api')
        self.assertEqual((out.returncode, out.stdout, out.stderr), (0, 'ok: lead notified (done)\n', ''))
        [event] = self.inbox()
        self.assertEqual((event['kind'], event['slug'], event['lead'], event['group'], event['source']),
                         ('done', 'api', 't1', 'g1', 'worker'))
        self.assertEqual((event['ahead'], event['dirty']), (0, 0))
        self.assertEqual(len(event['sha']), 40)
        self.assertTrue((self.root / 'done' / 'api.json').is_file())
        self.assertEqual([(i['kind'], i['status']) for i in self.ledger_items()], [('running', 'done')])

    def test_need_adds_ledger_item_without_marker(self):
        out = self.report('need', 'Use sqlite or postgres?', '--rec', 'sqlite', '--opt', 'sqlite',
                          '--opt', 'postgres', '--only-you')
        self.assertEqual(out.stdout, 'ok: lead notified (need)\n', out.stderr)
        [event] = self.inbox()
        self.assertEqual((event['question'], event['rec'], event['options'], event['only_you']),
                         ('Use sqlite or postgres?', 'sqlite', ['sqlite', 'postgres'], True))
        self.assertFalse((self.root / 'done' / 'api.json').exists())
        [item] = self.ledger_items()
        self.assertEqual((item['kind'], item['status'], item['ref'], item['rec']),
                         ('only-you', 'open', 'api', 'sqlite'))

    def test_failed_and_progress(self):
        self.ledger('add', 'running', 'worker api running', '--ref', 'api')
        self.assertEqual(self.report('progress', 'halfway').stdout, 'ok: lead notified (progress)\n')
        self.assertEqual(self.ledger_items()[0]['status'], 'open')
        self.assertEqual(self.report('failed', 'tests hang; tried x').stdout, 'ok: lead notified (failed)\n')
        self.assertEqual([e['kind'] for e in self.inbox()], ['progress', 'failed'])
        self.assertEqual(self.ledger_items()[0]['status'], 'done')

    def test_no_ledger_is_skipped_silently(self):
        (self.ledger_dir / 'proj.json').unlink()
        out = self.report('need', 'q?', '--rec', 'r')
        self.assertEqual((out.returncode, out.stderr), (0, ''))
        self.assertFalse((self.ledger_dir / 'proj.json').exists())

    def test_errors_are_one_line_and_never_reach_inbox(self):
        cases = [
            (('done', 'x' * 240), 'error: summary is 240 chars, max 200; shorten it'),
            (('done',), 'error: missing summary; usage: report.sh done "one line"'),
            (('need', 'q?'), 'error: need requires --rec "your recommended answer"'),
            (('done', 'x', '--rec', 'y'), 'error: --rec, --opt and --only-you are only for need'),
            (('shipped', 'x'), "error: unknown kind 'shipped'; use one of: done, need, failed, progress"),
            (('done', 'a', 'b'), 'error: too many arguments; quote the text: report.sh done "one line"'),
            (('done', 'x', '--bogus'), 'error: unknown option --bogus; see report.sh --help (put text starting with - after --)'),
            (('need', 'q?', '--rec', 'r', '--opt', 'o' * 61), 'error: option is 61 chars, max 60; shorten it'),
            (('done', 'x', '--slug', 'nope'), "error: no worker state for 'nope'; check the slug (status.sh --all)"),
        ]
        for args, expected in cases:
            with self.subTest(args=args[:2]):
                out = self.report(*args)
                self.assertNotEqual(out.returncode, 0)
                self.assertEqual(out.stdout, '')
                self.assertEqual(out.stderr, expected + '\n')
        self.assertEqual(self.inbox(), [])
        rejected = (self.root / 'inbox' / '_rejected.jsonl').read_text().splitlines()
        self.assertEqual(len(rejected), 2)  # only inputs that reached validation

    def test_double_dash_allows_text_starting_with_dash(self):
        self.assertEqual(self.report('done', '--', '-5% latency, cache warmed').stdout, 'ok: lead notified (done)\n')
        self.assertEqual(self.report('need', '--rec', 'yes', '--', '--force ok?').stdout, 'ok: lead notified (need)\n')
        self.assertEqual([(e['summary'], e['question']) for e in self.inbox()],
                         [('-5% latency, cache warmed', None), ('--force ok?', '--force ok?')])

    def test_outside_worktree_names_the_fix(self):
        out = self.report('done', 'x', cwd=self.tmp.name)
        self.assertEqual(out.stderr, 'error: this directory is not a lead worker worktree; pass --slug S\n')
        self.assertEqual(self.report('done', 'x', '--slug', 'api', cwd=self.tmp.name).returncode, 0)

    def test_short_sha_is_stored_as_the_full_sha(self):
        head = subprocess.run(['git', '-C', str(self.wt), 'rev-parse', 'HEAD'], capture_output=True,
                              text=True, check=True, timeout=30).stdout.strip()
        out = self.report('done', 'shipped the api', '--sha', head[:8])
        self.assertEqual((out.returncode, out.stdout, out.stderr),
                         (0, 'ok: lead notified (done)\n', ''))
        self.assertEqual(self.inbox()[0]['sha'], head)
        self.assertEqual(json.loads((self.root / 'done' / 'api.json').read_text())['sha'], head)

    def test_unknown_sha_is_one_line_that_names_the_fix(self):
        out = self.report('done', 'shipped', '--sha', 'deadbeef')
        self.assertEqual(out.returncode, 2)
        self.assertEqual(out.stdout, '')
        lines = out.stderr.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("unknown sha 'deadbeef'", lines[0])
        self.assertIn('rev-parse --verify deadbeef^{commit}', lines[0])
        self.assertEqual(self.inbox(), [])
        self.assertFalse((self.root / 'done' / 'api.json').exists())

    def test_report_done_shim(self):
        out = self.report('--slug', 'api', '--note', 'all good', script='report-done.sh', cwd=self.tmp.name)
        self.assertEqual(out.stdout, 'ok: lead notified (done)\n', out.stderr)
        self.assertEqual(self.inbox()[0]['summary'], 'all good')
        self.assertTrue((self.root / 'done' / 'api.json').is_file())

    def test_emit_from_lib_sh(self):
        script = f'source {SCRIPTS}/lib.sh; inbox_append api idle "quiet for a while"'
        subprocess.run(['bash', '-c', script], env=self.env, check=True, timeout=30)
        bad = subprocess.run(['bash', '-c', f'source {SCRIPTS}/lib.sh; inbox_append api blocked x'],
                             env=self.env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn('kind must be one of', bad.stderr)
        self.assertEqual([e['kind'] for e in self.inbox()], ['idle'])


class WatcherReportTests(unittest.TestCase):
    def load(self):
        spec = importlib.util.spec_from_file_location('lead_watch_rf', SCRIPTS / 'watch.py')
        watch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(watch)
        return watch

    def test_reported_final(self):
        watch = self.load()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse(watch.reported_final(root, 'api'))
            events.submit(root, events.draft('api', 'failed', 'tests hang'))
            watch.inbox_append(root, 'api', 'idle', 'quiet')
            self.assertTrue(watch.reported_final(root, 'api'))
            events.submit(root, events.draft('api', 'need', 'q?', question='q?', rec='r'))
            self.assertFalse(watch.reported_final(root, 'api'))


class WatcherSummaryTests(unittest.TestCase):
    def test_control_chars_and_del_are_stripped(self):
        spec = importlib.util.spec_from_file_location('lead_watch_cc', SCRIPTS / 'watch.py')
        watch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(watch)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertTrue(watch.inbox_append(root, 'api', 'idle', 'line\x7fone\ttwo\nthree\x00'))
            [event] = events.read_inbox(root, 'api')
            self.assertEqual(event['summary'], 'line one two three')


class AdoptTests(unittest.TestCase):
    """status.sh --adopt after a lead restart (fake hc: unknown terminal → exit 3 like hc)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root, self.fake, self.cwd = base / 'state', base / 'fake', base / 'repo'
        for d in (self.root, self.fake, self.cwd):
            d.mkdir()
        self.env = dict(os.environ, WORKTREE_WATCHERS_DIR=str(self.root), FAKE_HC_DIR=str(self.fake),
                        HC_TERMINAL_ID='t1', PATH=f'{HERE / "bin"}:{os.environ["PATH"]}')
        self.terms({'t1': {'name': 'lead', 'status': 'idle', 'app': 'pi'},
                    't8': {'name': 'live-lead', 'status': 'working', 'app': 'pi'},
                    't6': {'name': 'gone', 'state': 'finished', 'status': 'idle', 'app': 'pi'}})

    def terms(self, terms):
        (self.fake / 'state.json').write_text(json.dumps({'terminals': terms}))

    def reg(self, slug, lead, cwd=None):
        (self.root / f'{slug}.json').write_text(json.dumps(
            {'slug': slug, 'lead': {'terminal': lead, 'cwd': str(cwd or self.cwd)}}))

    def lead(self, slug):
        return json.loads((self.root / f'{slug}.json').read_text())['lead']['terminal']

    def adopt(self, env=None):
        return subprocess.run([str(SCRIPTS / 'status.sh'), '--adopt'], cwd=self.cwd, env=env or self.env,
                              capture_output=True, text=True, timeout=60)

    def test_adopts_only_dead_leads_in_this_cwd(self):
        other = Path(self.tmp.name) / 'other'
        other.mkdir()
        self.reg('gone', 't7')        # hc: not_found
        self.reg('finished', 't6')    # terminal finished
        self.reg('live', 't8')        # live Pi lead: never steal
        self.reg('elsewhere', 't7', cwd=other)
        self.reg('mine', 't1')
        self.reg('remote', 'm2/t3')   # another machine: never
        (self.root / 'inbox-seen').mkdir()
        (self.root / 'inbox-seen' / 't7.json').write_text(json.dumps({'gone': 4}))
        out = self.adopt()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(sorted(out.stdout.splitlines()),
                         ['adopted: finished (from t6)', 'adopted: gone (from t7)'])
        self.assertEqual([self.lead(s) for s in ('gone', 'finished', 'live', 'elsewhere', 'mine', 'remote')],
                         ['t1', 't1', 't8', 't7', 't1', 'm2/t3'])
        self.assertEqual(json.loads((self.root / 'gone.json').read_text())['adoptedFrom'], ['t7'])
        self.assertEqual(json.loads((self.root / 'inbox-seen' / 't1.json').read_text()), {'gone': 4})
        self.assertEqual(self.adopt().stdout, '', 'idempotent')

    def test_hc_failure_never_adopts(self):
        self.reg('gone', 't7')
        broken = Path(self.tmp.name) / 'broken'
        broken.mkdir()
        (broken / 'hc').write_text('#!/bin/sh\nexit 1\n')
        (broken / 'hc').chmod(0o755)
        out = self.adopt(dict(self.env, PATH=f'{broken}:{os.environ["PATH"]}'))
        self.assertEqual((out.returncode, out.stdout), (0, ''))
        self.assertEqual(self.lead('gone'), 't7')


class StallWaitTests(unittest.TestCase):
    def test_need_suppresses_stall_candidate(self):
        spec = importlib.util.spec_from_file_location('lead_watch_ev', SCRIPTS / 'watch.py')
        watch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(watch)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse(watch.waiting_on_lead(root, 'api'))
            events.submit(root, events.draft('api', 'need', 'q?', question='q?', rec='r'))
            self.assertTrue(watch.waiting_on_lead(root, 'api'))
            watch.inbox_append(root, 'api', 'nudged', 'n')  # watcher events do not count
            self.assertTrue(watch.waiting_on_lead(root, 'api'))
            events.submit(root, events.draft('api', 'progress', 'resumed'))
            self.assertTrue(watch.waiting_on_lead(root, 'api'))


if __name__ == '__main__':
    unittest.main()
