"""Lessons CLI (lessons.sh): one verified line per slice, appended under a lock.

Run: cd L/tests && timeout 120 python3 -m unittest test_lessons -v
"""
from __future__ import annotations

import _isolate  # noqa: F401  (first: sets PI_LEAD_TEST and temp state dirs)
import datetime
import os
import re
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
LIB = SKILL / "lib"
LESSONS_SH = SKILL / "scripts" / "lessons.sh"

sys.path.insert(0, str(LIB))
import statepath  # noqa: E402

BULLET_RE = re.compile(r"^- (\d{4}-\d{2}-\d{2}) ([a-z0-9-]+): (.+)$")
TODAY = datetime.date.today().isoformat()
REPEAT_NOTE = (
    "note: this lesson repeats an earlier one; turn it into a check or a script instead of more text"
)
REAL_LESSONS_DIR = statepath.real_state_root() / "lessons"


def git_init(path: Path) -> None:
    """A repository with one commit, so the project name has a main worktree to come from."""
    subprocess.run(["git", "init", "-b", "main", str(path)], check=True, capture_output=True)
    for key, value in (("user.email", "t@example.invalid"), ("user.name", "T")):
        subprocess.run(["git", "-C", str(path), "config", key, value], check=True, capture_output=True)
    (path / "f").write_text("x\n")
    subprocess.run(["git", "-C", str(path), "add", "f"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "commit", "-m", "c"], check=True, capture_output=True)


def names(directory: Path) -> set[str]:
    """Every entry in one directory, so a stray temp file shows up."""
    return {path.name for path in directory.iterdir()}


class LessonsTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="lead-lessons-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.lessons_dir = self.root / "lessons"
        self.env = {**os.environ, "LEAD_LESSONS_DIR": str(self.lessons_dir)}

    def run_lessons(
        self,
        *args: str,
        env: dict[str, str] | None = None,
        cwd: Path | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(LESSONS_SH), *args],
            env=env or self.env,
            cwd=cwd,
            text=True,
            capture_output=True,
            check=check,
            timeout=60,
        )

    def file_text(self, project: str = "proj") -> str:
        return (self.lessons_dir / f"{project}.md").read_text()

    def bullets(self, project: str = "proj") -> list[tuple[str, str, str]]:
        found = []
        for line in self.file_text(project).splitlines():
            match = BULLET_RE.match(line)
            if match:
                found.append((match.group(1), match.group(2), match.group(3)))
        return found

    def assert_error_line(self, proc: subprocess.CompletedProcess, fragment: str) -> None:
        self.assertEqual(proc.returncode, 2, proc.stderr)
        lines = [line for line in proc.stderr.strip().splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, proc.stderr)
        self.assertTrue(lines[0].startswith("error: "), proc.stderr)
        self.assertIn(fragment, lines[0])
        self.assertNotIn("Traceback", proc.stderr)
        self.assertEqual(proc.stdout, "")

    def test_add_writes_header_and_one_dated_bullet(self) -> None:
        proc = self.run_lessons("--project", "proj", "add", "s10-lessons", "reuse the plan project name")
        self.assertEqual(proc.stdout.strip(), "ok: lesson added for s10-lessons")
        text = self.file_text()
        self.assertEqual(text, f"# Lessons: proj\n\n- {TODAY} s10-lessons: reuse the plan project name\n")
        self.assertEqual(self.bullets(), [(TODAY, "s10-lessons", "reuse the plan project name")])

    def test_second_slug_appends_after_the_first(self) -> None:
        self.run_lessons("--project", "proj", "add", "first", "one")
        self.run_lessons("--project", "proj", "add", "second", "two")
        self.assertEqual(self.file_text(), f"# Lessons: proj\n\n- {TODAY} first: one\n- {TODAY} second: two\n")

    def test_one_line_per_slug(self) -> None:
        self.run_lessons("--project", "proj", "add", "first", "one")
        before = self.file_text()
        proc = self.run_lessons("--project", "proj", "add", "first", "another", check=False)
        self.assert_error_line(proc, "first already has a lesson; one line per slice")
        self.assertEqual(self.file_text(), before)

    def test_repeat_text_is_added_with_a_note_after_ok(self) -> None:
        self.run_lessons("--project", "proj", "add", "first", "Always read the file first")
        proc = self.run_lessons("--project", "proj", "add", "second", "always  READ the File   first")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = proc.stdout.strip().splitlines()
        self.assertEqual(lines, ["ok: lesson added for second", REPEAT_NOTE])
        self.assertEqual(len(self.bullets()), 2)

    def test_bad_input_is_one_error_line(self) -> None:
        cases = {
            "Bad_Slug": "invalid slug",
            "a" * 17: "invalid slug",
            "First": "invalid slug",
        }
        for slug, fragment in cases.items():
            with self.subTest(slug=slug):
                self.assert_error_line(
                    self.run_lessons("--project", "proj", "add", slug, "text", check=False), fragment
                )
        text_cases = {
            "": "text is empty",
            "a\nb": "must be one line",
            "a\tb": "must be one line",
            "x" * 201: "max 200",
        }
        for text, fragment in text_cases.items():
            with self.subTest(text=text[:12]):
                self.assert_error_line(
                    self.run_lessons("--project", "proj", "add", "slug", text, check=False), fragment
                )
        self.assertFalse((self.lessons_dir / "proj.md").exists())

    def test_text_is_stripped_and_limited_at_the_edge(self) -> None:
        longest = "x" * 200
        self.run_lessons("--project", "proj", "add", "slug", f"  {longest}  ")
        self.assertEqual(self.bullets(), [(TODAY, "slug", longest)])

    def test_dash_leading_text_is_a_lesson_not_an_option(self) -> None:
        self.run_lessons("--project", "proj", "add", "first", "-x flag is wrong")
        self.run_lessons("--project", "proj", "add", "second", "--", "-y is also wrong")
        self.assertEqual(
            self.bullets(),
            [(TODAY, "first", "-x flag is wrong"), (TODAY, "second", "-y is also wrong")],
        )

    def test_show_missing_file(self) -> None:
        proc = self.run_lessons("--project", "proj", "show")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "no lessons yet for proj")

    def test_show_prints_the_file(self) -> None:
        self.run_lessons("--project", "proj", "add", "first", "one")
        proc = self.run_lessons("--project", "proj", "show")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, self.file_text())

    def test_project_flag_overrides_and_default_is_the_main_repo_name(self) -> None:
        self.run_lessons("--project", "flagproj", "add", "first", "one")
        self.assertTrue((self.lessons_dir / "flagproj.md").is_file())
        repo = self.root / "myrepo"
        git_init(repo)
        checkout = repo / "sub"
        checkout.mkdir()
        self.run_lessons("add", "first", "default project", cwd=checkout)
        self.assertTrue((self.lessons_dir / "myrepo.md").is_file())
        self.assertIn("# Lessons: myrepo", (self.lessons_dir / "myrepo.md").read_text())
        self.assertEqual(
            names(self.lessons_dir),
            {"flagproj.md", "flagproj.md.lock", "myrepo.md", "myrepo.md.lock"},
        )

    def test_only_the_file_and_its_lock_remain(self) -> None:
        self.run_lessons("--project", "proj", "add", "first", "one")
        self.assertEqual(names(self.lessons_dir), {"proj.md", "proj.md.lock"})

    def test_concurrent_adds_never_lose_a_line(self) -> None:
        def one_add(index: int) -> str:
            done = subprocess.run(
                [str(LESSONS_SH), "--project", "proj", "add", f"slug{index}", f"lesson {index}"],
                env=self.env,
                text=True,
                capture_output=True,
                check=True,
                timeout=60,
            )
            return done.stdout.strip()

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(one_add, index) for index in range(8)]
            outputs = [future.result() for future in as_completed(futures)]
        self.assertEqual(len(outputs), 8)
        self.assertEqual(len(self.bullets()), 8)
        self.assertTrue(self.file_text().startswith("# Lessons: proj\n\n- "))

    def test_guard_refuses_the_real_lessons_dir(self) -> None:
        target = REAL_LESSONS_DIR / "proj.md"
        if not statepath.is_test_run():
            self.fail("PI_LEAD_TEST must be 1 for a real-dir test")
        try:
            statepath.guard_write(target)
        except statepath.StateGuardError:
            pass
        else:
            self.fail(f"guard regressed: guard_write({target}) did not refuse; not running the real-dir call")
        self.assertFalse(target.exists(), f"{target} already existed before this run")
        env = {**os.environ, "PI_LEAD_TEST": "1", "LEAD_LESSONS_DIR": str(REAL_LESSONS_DIR)}
        proc = self.run_lessons("--project", "proj", "add", "first", "a test must never land here",
                                env=env, check=False)
        self.assertNotEqual(proc.returncode, 0, proc.stdout)
        lines = [line for line in proc.stderr.strip().splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, proc.stderr)
        self.assertTrue(lines[0].startswith("error: refuse:"), proc.stderr)
        self.assertFalse(target.exists(), f"the refusal wrote {target}")

if __name__ == "__main__":
    unittest.main()
