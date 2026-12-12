"""activity.py: a worker whose Pi background subagents still write output counts as running.

Run: cd tests && timeout 120 python3 -m unittest test_activity -v
PI_SUBAGENTS_TMP points at a temp dir, so the real /tmp/pi-subagents-<uid> is never read.
"""
import _isolate  # noqa: F401  (first: sets PI_LEAD_TEST and temp state dirs)
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'lib'))
import activity  # noqa: E402

WORKTREE = '/home/x/.herdr/worktrees/repo/slug'


class HelpersActiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        prior = os.environ.get('PI_SUBAGENTS_TMP')
        os.environ['PI_SUBAGENTS_TMP'] = str(self.base)
        self.addCleanup(self.restore_env, prior)

    def restore_env(self, prior):
        if prior is None:
            os.environ.pop('PI_SUBAGENTS_TMP', None)
        else:
            os.environ['PI_SUBAGENTS_TMP'] = prior

    def write_output(self, worktree, age_sec=0.0):
        tasks = self.base / worktree.strip('/').replace('/', '-') / 'sess' / 'tasks'
        tasks.mkdir(parents=True, exist_ok=True)
        path = tasks / 'a.output'
        path.write_text('x')
        if age_sec:
            stamp = time.time() - age_sec
            os.utime(path, (stamp, stamp))
        return path

    def test_fresh_output_means_the_helpers_are_active(self):
        self.assertFalse(activity.helpers_active(WORKTREE))
        self.write_output(WORKTREE)
        self.assertTrue(activity.helpers_active(WORKTREE))

    def test_output_older_than_the_fresh_window_is_not_active(self):
        self.write_output(WORKTREE, age_sec=600)
        self.assertFalse(activity.helpers_active(WORKTREE))

    def test_another_worktrees_folder_does_not_count(self):
        self.write_output('/home/x/.herdr/worktrees/repo/other')
        self.assertFalse(activity.helpers_active(WORKTREE))

    def test_without_a_worktree_the_answer_is_false(self):
        self.write_output(WORKTREE)
        self.assertFalse(activity.helpers_active(''))

    def test_now_bounds_the_fresh_window(self):
        self.write_output(WORKTREE, age_sec=100)
        now = time.time()
        self.assertTrue(activity.helpers_active(WORKTREE, now=now))
        self.assertFalse(activity.helpers_active(WORKTREE, now=now + 200))

    def test_the_fresh_window_is_three_minutes(self):
        self.assertEqual(activity.HELPER_FRESH_SECONDS, 180)


if __name__ == '__main__':
    unittest.main()
