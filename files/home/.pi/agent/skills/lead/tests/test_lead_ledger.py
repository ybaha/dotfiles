"""Tests for lead ledger CLI (ledger.sh)."""
from __future__ import annotations

import _isolate  # noqa: F401  (first: sets PI_LEAD_TEST and temp state dirs)
import json
import os
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

HERE = Path(__file__).resolve().parent
LEDGER_SH = HERE.parent / "scripts" / "ledger.sh"


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lead-ledger-")
        self.addCleanup(self.tmp.cleanup)
        self.ledger_dir = Path(self.tmp.name) / "ledger"
        self.ledger_dir.mkdir()
        self.env = {**os.environ, "LEDGER_DIR": str(self.ledger_dir), "LEDGER_PROJECT": "testproj"}

    def run_ledger(self, *args: str, env: dict | None = None, check: bool = True) -> subprocess.CompletedProcess:
        e = {**(env or self.env)}
        return subprocess.run(
            [str(LEDGER_SH), *args],
            env=e,
            text=True,
            capture_output=True,
            check=check,
        )

    def load_json(self) -> dict:
        path = self.ledger_dir / "testproj.json"
        return json.loads(path.read_text())

    def test_add_ids_never_reused(self):
        ids = [self.run_ledger("add", "need", f"q{i}").stdout.strip() for i in range(3)]
        self.assertEqual(ids, ["1", "2", "3"])
        self.run_ledger("done", "2")
        new_id = self.run_ledger("add", "need", "q3").stdout.strip()
        self.assertEqual(new_id, "4")
        doc = self.load_json()
        self.assertEqual(doc["next_id"], 5)
        self.assertEqual(len(doc["items"]), 4)

    def test_answer_variants(self):
        self.run_ledger("add", "need", "no rec")
        r = self.run_ledger("answer", "1", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.run_ledger("add", "need", "with rec", "--rec", "pick A")
        out = self.run_ledger("answer", "2").stdout
        self.assertIn("answered: pick A", out)
        r2 = self.run_ledger("answer", "2", "custom", check=False)
        self.assertNotEqual(r2.returncode, 0)  # already answered
        self.run_ledger("add", "running", "x")
        r3 = self.run_ledger("answer", "3", check=False)
        self.assertNotEqual(r3.returncode, 0)

    def test_answer_with_text_and_default_rec(self):
        self.run_ledger("add", "need", "q", "--rec", "yes")
        out = self.run_ledger("answer", "1", "explicit").stdout
        self.assertIn("#1 answered: explicit", out)
        self.run_ledger("reopen", "1")
        out2 = self.run_ledger("answer", "1").stdout
        self.assertIn("#1 answered: yes", out2)

    def test_answer_all_defaults(self):
        self.run_ledger("add", "need", "a", "--rec", "ra")
        self.run_ledger("add", "need", "b")
        out = self.run_ledger("answer-all-defaults").stdout
        self.assertIn("#1 answered: ra", out)
        self.assertIn("#2 no recommendation, left open", out)

    def test_park_undo_done_reopen(self):
        self.run_ledger("add", "need", "n", "--rec", "r")
        self.run_ledger("park", "1", "--revive", "when idle")
        doc = self.load_json()
        self.assertEqual(doc["items"][0]["kind"], "parked")
        self.assertEqual(doc["items"][0]["was"], "need")
        self.run_ledger("add", "decided", "d")
        self.run_ledger("undo", "2")
        self.assertEqual(self.load_json()["items"][1]["status"], "undone")
        r = self.run_ledger("undo", "1", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.run_ledger("add", "only-you", "u")
        self.run_ledger("done", "3")
        self.run_ledger("reopen", "1")
        it = self.load_json()["items"][0]
        self.assertEqual(it["status"], "open")
        self.assertEqual(it["answer"], "")

    def test_ls_filters(self):
        self.run_ledger("add", "need", "n1")
        self.run_ledger("add", "running", "r1")
        self.run_ledger("done", "1")
        open_only = self.run_ledger("ls", "--open").stdout
        self.assertIn("#2", open_only)
        self.assertNotIn("#1 ", open_only.split("\n")[0] if open_only else "")
        kinds = self.run_ledger("ls", "--kind", "running").stdout
        self.assertIn("running", kinds)
        arr = json.loads(self.run_ledger("ls", "--json").stdout)
        self.assertEqual(len(arr), 2)
        empty = self.run_ledger("--project", "emptyproj", "ls", "--json").stdout
        self.assertEqual(empty.strip(), "[]")

    def test_reply_complex(self):
        self.run_ledger("add", "need", "n1", "--rec", "a1")
        self.run_ledger("add", "need", "n2", "--rec", "a2")
        self.run_ledger("add", "need", "n3", "--rec", "a3")
        self.run_ledger("add", "need", "n4", "--rec", "a4")
        out = self.run_ledger(
            "reply",
            "ok 1 3, park 2, defaults for the rest",
        ).stdout
        self.assertIn("#1 answered", out)
        self.assertIn("#2 parked", out)
        self.assertIn("#3 answered", out)
        self.assertIn("#4 answered", out)

    def test_reply_no_skip_unknown(self):
        self.run_ledger("add", "need", "n", "--rec", "r")
        self.run_ledger("add", "need", "n2", "--rec", "r2")
        out = self.run_ledger("reply", "no 4").stdout
        self.assertIn("#4 not an open need, skipped", out)
        self.run_ledger("add", "need", "s")
        out2 = self.run_ledger("reply", "skip 2").stdout
        self.assertIn("#2 answered: no", out2)
        self.run_ledger("add", "need", "x", "--rec", "rx")
        r = self.run_ledger("reply", "ok 1, frobnicate 3", check=False)
        self.assertEqual(r.returncode, 3)
        self.assertIn('unknown: "frobnicate 3"', r.stdout)
        self.assertIn("#1 answered", r.stdout)

    def test_length_and_newline(self):
        long = "x" * 301
        r = self.run_ledger("add", "need", long, check=False)
        self.assertNotEqual(r.returncode, 0)
        r2 = self.run_ledger("add", "need", "hello\nworld", check=False)
        self.assertEqual(r2.returncode, 0)
        self.assertEqual(self.load_json()["items"][0]["text"], "hello world")

    def test_render_sections(self):
        self.run_ledger("add", "need", "need1")
        self.run_ledger("add", "only-you", "you1")
        self.run_ledger("add", "running", "run1")
        self.run_ledger("add", "need", "p", "--rec", "r")
        self.run_ledger("park", "4", "--revive", "later")
        self.run_ledger("add", "decided", "dec1")
        self.run_ledger("add", "need", "done1", "--rec", "d")
        self.run_ledger("answer", "6")
        md = self.run_ledger("render").stdout
        ni = md.find("## Needs you")
        ru = md.find("## Running")
        pa = md.find("## Parked")
        de = md.find("## Decided for you")
        do = md.find("## Done / answered")
        self.assertTrue(ni < ru < pa < de < do)
        self.assertIn("undo #5", md)

    def test_concurrent_add(self):
        def one_add(i: int) -> str:
            r = subprocess.run(
                [str(LEDGER_SH), "add", "need", f"c{i}"],
                env=self.env,
                text=True,
                capture_output=True,
                check=True,
            )
            return r.stdout.strip()

        with ThreadPoolExecutor(max_workers=8) as ex:
            ids = [f.result() for f in as_completed(ex.submit(one_add, i) for i in range(8))]
        self.assertEqual(len(set(ids)), 8)
        doc = self.load_json()
        json.dumps(doc)  # valid
        self.assertEqual(len(doc["items"]), 8)

    def test_project_resolution(self):
        git_root = Path(self.tmp.name) / "myrepo"
        git_root.mkdir()
        subprocess.run(["git", "init", "-b", "main"], cwd=git_root, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.email", "t@example.invalid"],
            cwd=git_root,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.name", "T"],
            cwd=git_root,
            check=True,
            capture_output=True,
        )
        (git_root / "f").write_text("x\n")
        subprocess.run(["git", "add", "f"], cwd=git_root, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "c"], cwd=git_root, check=True, capture_output=True)
        env = {**os.environ, "LEDGER_DIR": str(self.ledger_dir)}
        subprocess.run([str(LEDGER_SH), "add", "need", "q"], cwd=git_root, env=env, check=True, capture_output=True)
        self.assertTrue((self.ledger_dir / "myrepo.json").is_file())
        wt = Path(self.tmp.name) / "wt-checkout"
        subprocess.run(
            ["git", "worktree", "add", str(wt), "-b", "wt-branch", "main"],
            cwd=git_root,
            check=True,
            capture_output=True,
        )
        subprocess.run([str(LEDGER_SH), "add", "need", "q2"], cwd=wt, env=env, check=True, capture_output=True)
        doc = json.loads((self.ledger_dir / "myrepo.json").read_text())
        self.assertEqual(len(doc["items"]), 2)
        env2 = {**env, "LEDGER_PROJECT": "fromenv"}
        subprocess.run([str(LEDGER_SH), "add", "need", "e"], cwd=git_root, env=env2, check=True, capture_output=True)
        self.assertTrue((self.ledger_dir / "fromenv.json").is_file())
        subprocess.run(
            [str(LEDGER_SH), "--project", "flagproj", "add", "need", "f"],
            cwd=git_root,
            env=env,
            check=True,
            capture_output=True,
        )
        self.assertTrue((self.ledger_dir / "flagproj.json").is_file())

    def test_reply_ok_multi_id_forms(self):
        for i in range(1, 5):
            self.run_ledger("add", "need", f"n{i}", "--rec", f"a{i}")
        for text in ("ok 1,3", "ok 1 and 3", "ok #1 #3", "ok 1, 3", "ok #1, #3"):
            with self.subTest(text=text):
                for i in range(1, 5):
                    subprocess.run(
                        [str(LEDGER_SH), "reopen", str(i)], env=self.env, capture_output=True)
                out = self.run_ledger("reply", text).stdout
                self.assertIn("#1 answered", out)
                self.assertIn("#3 answered", out)

    def test_reply_superscript_unknown_no_traceback(self):
        self.run_ledger("add", "need", "n", "--rec", "r")
        r = self.run_ledger("reply", "ok ²", check=False)
        self.assertEqual(r.returncode, 3)
        self.assertIn('unknown: "ok ²"', r.stdout)
        self.assertNotIn("Traceback", r.stderr)

    def test_corrupt_ledger_one_stderr_line(self):
        (self.ledger_dir / "testproj.json").write_text("{")
        r = self.run_ledger("ls", "--json", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("ledger unreadable:", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(len(r.stderr.strip().splitlines()), 1)

    def test_ledger_dir_files_only(self):
        self.run_ledger("add", "need", "x")
        names = {p.name for p in self.ledger_dir.iterdir()}
        allowed = {"testproj.json", ".testproj.lock"}
        # temp files should not remain
        self.assertTrue(names <= allowed | {n for n in names if n.startswith("testproj.json.tmp")})
        self.assertFalse(any(n.startswith("testproj.json.tmp") for n in names))


if __name__ == "__main__":
    unittest.main()
