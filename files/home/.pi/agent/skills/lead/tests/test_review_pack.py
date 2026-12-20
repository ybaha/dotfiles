"""review.py / review-pack.sh: the one file a reviewer reads for a slice."""

import _isolate  # noqa: F401  (first: it points every state dir at one temp dir)

import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
LIB = SKILL / "lib"
SCRIPTS = SKILL / "scripts"

sys.path.insert(0, str(LIB))
import review  # noqa: E402
import statepath  # noqa: E402
import verify  # noqa: E402

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
LONG_FILE = "".join(f"line{index} = {index}\n" for index in range(60))
SECTIONS = [
    "# Review package: api (pack 1)",
    "## Brief",
    "## Commits",
    "## Diff stat",
    "## Diff",
    "## Verify",
    "## Check results (run by lead, not by reviewer)",
    "## Reviewer output format",
]


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run([*GIT, "-C", str(cwd), *args], capture_output=True, text=True, check=True, timeout=60)
    return done.stdout.strip()


def section(text: str, name: str) -> str:
    """The body of one ``## <name>`` section, up to the next section or the end."""
    start = text.index(f"## {name}\n")
    rest = text[start + len(f"## {name}\n") :]
    end = rest.find("\n## ")
    return rest if end < 0 else rest[:end]


class PackCase(unittest.TestCase):
    """A temp repo (base commit + two worker commits), temp state, temp reviews, a pinned brief."""

    slug = "api"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / "state"
        self.root.mkdir()
        self.reviews = base / "reviews"
        self.wt = base / "wt"
        subprocess.run([*GIT, "init", "-q", "-b", "master", str(self.wt)], check=True, timeout=60)
        (self.wt / "src").mkdir()
        (self.wt / "src" / "a.py").write_text("a = 1\n")
        (self.wt / "src" / "long.py").write_text(LONG_FILE)
        (self.wt / "notes").mkdir()
        (self.wt / "notes" / "n.md").write_text("n\n")
        (self.wt / "build").mkdir()
        (self.wt / "build" / "old.txt").write_text("build marker\n")
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-q", "-m", "base commit")
        self.base_sha = git(self.wt, "rev-parse", "HEAD")
        git(self.wt, "checkout", "-q", "-b", "work")
        self.first = self.commit("src/a.py", "a = 2\n")
        self.head = self.commit("notes/n.md", "n2\n")
        self.brief = base / "brief.md"
        self.brief.write_text("# Slice\n\nDo the thing.\n")
        self.env = dict(
            os.environ,
            WORKTREE_WATCHERS_DIR=str(self.root),
            LEAD_REVIEWS_DIR=str(self.reviews),
            LEAD_VERIFY_AUTO="0",
        )
        self.write_state()

    def commit(self, path: str, text: str = "x\n") -> str:
        target = self.wt / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-q", "-m", f"touch {path}")
        return git(self.wt, "rev-parse", "HEAD")

    def commit_bytes(self, path: str, data: bytes) -> str:
        target = self.wt / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-q", "-m", f"touch {path}")
        return git(self.wt, "rev-parse", "HEAD")

    def rename(self, old: str, new: str, text: str) -> str:
        """``git mv`` plus an edit, so the rename is detected with content changes."""
        git(self.wt, "mv", old, new)
        (self.wt / new).write_text(text)
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-q", "-m", f"rename {old} to {new}")
        return git(self.wt, "rev-parse", "HEAD")

    def write_state(self, *, fix: dict | None = None, brief: Path | None = None,
                    header: dict | None = None) -> None:
        state: dict[str, object] = {
            "slug": self.slug,
            "terminal": "t9",
            "worktreePath": str(self.wt),
            "base": "master",
            "repoRoot": str(self.wt),
            "lead": {"terminal": "t1", "cwd": str(self.wt)},
            "group": None,
            "next": False,
            "baseSha": self.base_sha,
            "brief": str(brief or self.brief),
            "header": header,
        }
        if fix is not None:
            state["fix"] = fix
        (self.root / f"{self.slug}.json").write_text(json.dumps(state))

    def pack(self, *args: str, env: dict | None = None, timeout: int = 60) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(SCRIPTS / "review-pack.sh"), self.slug, *args],
            env=env or self.env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def build(self, *args: str, env: dict | None = None) -> Path:
        out = self.pack(*args, env=env)
        self.assertEqual((out.returncode, out.stderr), (0, ""))
        path = Path(out.stdout.strip())
        self.assertTrue(path.is_file(), out.stdout)
        return path


class NumberingTests(PackCase):
    def test_packs_number_up_and_never_overwrite(self):
        self.assertEqual(self.build().name, "pack-1.md")
        second = self.build()
        self.assertEqual(second.name, "pack-2.md")
        self.assertEqual(second.parent, self.reviews / self.slug)
        first = self.reviews / self.slug / "pack-1.md"
        self.assertIn("(pack 1)", first.read_text())
        self.assertIn("(pack 2)", second.read_text())

    def test_numbering_skips_a_gap_and_ignores_other_names(self):
        directory = self.reviews / self.slug
        directory.mkdir(parents=True)
        (directory / "pack-7.md").write_text("old\n")
        (directory / "pack-x.md").write_text("junk\n")
        self.assertEqual(self.build().name, "pack-8.md")

    def test_an_existing_pack_is_never_replaced(self):
        directory = self.reviews / self.slug
        directory.mkdir(parents=True)
        for number in (1, 2):
            (directory / f"pack-{number}.md").write_text(f"old {number}\n")
        third = self.build()
        self.assertEqual(third.name, "pack-3.md")
        self.assertIn("(pack 3)", third.read_text())
        for number in (1, 2):
            self.assertEqual((directory / f"pack-{number}.md").read_text(), f"old {number}\n")

    def test_a_taken_pack_number_moves_to_the_next_one_and_leaves_no_temp_file(self):
        directory = self.reviews / self.slug
        directory.mkdir(parents=True)
        (directory / "pack-1.md").write_text("old\n")
        target = review.write_pack(directory, 1, lambda number: f"pack {number}\n")
        self.assertEqual(target.name, "pack-2.md")
        self.assertEqual(target.read_text(), "pack 2\n")
        self.assertEqual((directory / "pack-1.md").read_text(), "old\n")
        self.assertEqual(sorted(path.name for path in directory.iterdir()), ["pack-1.md", "pack-2.md"])


class ContentTests(PackCase):
    def test_sections_are_present_in_order(self):
        text = self.build().read_text()
        positions = [text.index(marker) for marker in SECTIONS]
        self.assertEqual(positions, sorted(positions), text[:400])
        self.assertIn("Do the thing.", section(text, "Brief"))
        commits = section(text, "Commits")
        self.assertIn("touch src/a.py", commits)
        self.assertIn("touch notes/n.md", commits)
        self.assertIn("src/a.py", section(text, "Diff stat"))
        self.assertIn("+a = 2", section(text, "Diff"))
        self.assertIn("P0|P1|P2 | file:line | finding | fix", text)
        self.assertTrue(text.endswith("— or `none`.\n"))

    def test_range_starts_at_the_pinned_base(self):
        text = self.build().read_text()
        self.assertIn(f"Base: {self.base_sha}. Range: {self.base_sha}..{self.head}\n", text)
        self.assertNotIn("base commit", section(text, "Commits"))  # the log starts after the base
        self.assertNotIn("fix round", text)

    def test_no_pinned_brief_says_so(self):
        (self.root / f"{self.slug}.json").write_text(
            json.dumps({**json.loads((self.root / f"{self.slug}.json").read_text()), "brief": None})
        )
        self.assertEqual(section(self.build().read_text(), "Brief").strip(), "(no pinned brief)")

    def test_an_unreadable_pinned_brief_names_its_path(self):
        gone = Path(self.tmp.name) / "gone.md"
        self.write_state(brief=gone)
        self.assertEqual(
            section(self.build().read_text(), "Brief").strip(),
            f"(pinned brief unreadable: {gone})",
        )

    def test_non_utf8_bytes_in_a_diff_do_not_stop_the_pack(self):
        self.commit_bytes("src/latin.py", b"marker = 1\n# \xff\xfe\n")
        text = self.build().read_text()  # strict decode: the pack itself must be valid UTF-8
        self.assertIn("+marker = 1", section(text, "Diff"))

    def test_brief_content_with_a_fence_gets_a_longer_fence(self):
        self.brief.write_text("# Slice\n\n```sh\nmake check\n```\n")
        body = section(self.build().read_text(), "Brief")
        self.assertIn("````\n# Slice\n\n```sh\nmake check\n```\n````\n", body)


class RangeTests(PackCase):
    def test_since_narrows_the_diff(self):
        before = self.commit("src/old.py", "old = 1\n")
        self.head = self.commit("src/new.py", "new = 1\n")
        text = self.build("--since", before).read_text()
        self.assertIn(f"Range: {before}..{self.head}\n", text)
        diff = section(text, "Diff")
        self.assertIn("src/new.py", diff)
        self.assertNotIn("src/old.py", diff)  # committed before --since
        self.assertNotIn("a = 2", diff)
        self.assertIn("touch src/new.py", section(text, "Commits"))
        self.assertNotIn("touch src/a.py", section(text, "Commits"))

    def test_since_overrides_fix_history_and_is_not_labelled_as_a_fix_round(self):
        self.write_state(fix={"round": 1, "parked": False, "history": [
            {"round": 1, "role": "impl", "at": 1.0, "findings": "f1.md", "fromHead": self.first},
        ]})
        text = self.build("--since", self.base_sha).read_text()
        self.assertNotIn("fix round", text)
        self.assertIn(f"Range: {self.base_sha}..{self.head}\n", text)
        self.assertIn("+a = 2", section(text, "Diff"))

    def test_a_fix_head_recorded_as_a_short_sha_still_resolves(self):
        self.write_state(fix={"round": 1, "parked": False, "history": [
            {"round": 1, "role": "impl", "at": 1.0, "findings": "f1.md", "fromHead": self.first[:7]},
        ]})
        text = self.build().read_text()
        self.assertIn(f"Range: {self.first}..{self.head} (fix round 1 diff only)\n", text)
        self.assertNotIn("touch src/a.py", section(text, "Commits"))

    def test_last_fix_round_head_is_the_default_range(self):
        self.write_state(fix={"round": 2, "parked": False, "history": [
            {"round": 1, "role": "impl", "at": 1.0, "findings": "f1.md", "fromHead": self.first},
            {"round": 2, "role": "impl", "at": 2.0, "findings": "f2.md", "fromHead": self.first},
        ]})
        text = self.build().read_text()
        self.assertIn(f"Range: {self.first}..{self.head} (fix round 2 diff only)\n", text)
        self.assertIn("touch notes/n.md", section(text, "Commits"))
        self.assertNotIn("touch src/a.py", section(text, "Commits"))
        self.assertNotIn("a = 2", section(text, "Diff"))

    def test_fix_history_with_a_round_number_that_is_missing_falls_back_to_its_position(self):
        self.write_state(fix={"round": 1, "history": [{"role": "impl", "fromHead": self.first}]})
        self.assertIn("(fix round 1 diff only)", self.build().read_text())

    def test_a_fix_head_gone_from_the_repo_is_one_error_naming_the_fix(self):
        self.write_state(fix={"round": 1, "history": [{"fromHead": "0" * 40}]})
        out = self.pack()
        self.assertEqual((out.returncode, out.stdout), (2, ""))
        self.assertEqual(
            out.stderr,
            f"error: fix round 1 head 0000000 is gone from {self.wt} (rewritten history?);"
            f" pass --since {self.base_sha[:7]} to review the whole diff\n",
        )
        self.assertFalse(self.reviews.exists())


class GeneratedTests(PackCase):
    def test_lockfile_is_listed_and_not_shown(self):
        self.commit("package-lock.json", '{"lock": "generated-marker"}\n')
        text = self.build().read_text()
        self.assertIn("Skipped (generated): package-lock.json", section(text, "Diff"))
        self.assertNotIn("generated-marker", section(text, "Diff"))
        self.assertIn("package-lock.json", section(text, "Diff stat"))

    def test_minified_bundles_and_build_output_are_generated(self):
        self.commit("web/app.min.js", "minified-marker\n")
        self.commit("build/out.txt", "build-marker\n")
        self.commit("node_modules/x/index.js", "modules-marker\n")
        text = self.build().read_text()
        skipped = [line for line in text.splitlines() if line.startswith("Skipped (generated): ")][0]
        self.assertEqual(
            sorted(skipped[len("Skipped (generated): ") :].split(", ")),
            ["build/out.txt", "node_modules/x/index.js", "web/app.min.js"],
        )
        for marker in ("minified-marker", "build-marker", "modules-marker"):
            self.assertNotIn(marker, section(text, "Diff"))

    def test_only_generated_files_leaves_an_empty_diff_and_a_skip_line(self):
        self.write_state()
        git(self.wt, "reset", "-q", "--hard", self.base_sha)
        self.commit("uv.lock", "lock\n")
        text = self.build().read_text()
        self.assertEqual(section(text, "Diff").strip().splitlines()[-1], "Skipped (generated): uv.lock")


class RenameTests(PackCase):
    """A rename has to start in the base commit: git cannot pair a file created inside the range."""

    def test_the_diff_shows_the_rename_with_both_names(self):
        self.rename("src/long.py", "src/renamed.py", LONG_FILE.replace("line0 = 0", "line0 = 99"))
        diff = section(self.build().read_text(), "Diff")
        self.assertIn("rename from src/long.py", diff)
        self.assertIn("rename to src/renamed.py", diff)
        self.assertIn("+line0 = 99", diff)

    def test_a_renamed_generated_file_is_listed_with_both_names(self):
        self.rename("build/old.txt", "build/new.txt", "build marker\n")
        diff = section(self.build().read_text(), "Diff")
        self.assertIn("Skipped (generated): build/old.txt -> build/new.txt", diff)

    def test_a_renamed_file_over_the_cap_is_listed_with_both_names(self):
        self.write_state()
        git(self.wt, "reset", "-q", "--hard", self.base_sha)
        self.rename("src/long.py", "src/huge.py", LONG_FILE.replace("line0 = 0", "line0 = 99"))
        self.commit("src/small.py", "small = 1\n")
        diff = section(self.build(env=dict(self.env, LEAD_REVIEW_MAX_BYTES="300")).read_text(), "Diff")
        self.assertIn("+small = 1", diff)
        self.assertIn("Skipped (size cap): src/long.py -> src/huge.py", diff)
        self.assertNotIn("rename to src/huge.py", diff)


class SizeCapTests(PackCase):
    def test_size_cap_cuts_on_a_file_edge_and_lists_the_rest(self):
        self.write_state()
        git(self.wt, "reset", "-q", "--hard", self.base_sha)
        self.commit("a-small.py", "small = 1\n")
        self.commit("z-big1.txt", "one\n" * 600)
        self.commit("z-big2.txt", "two\n" * 600)
        env = dict(self.env, LEAD_REVIEW_MAX_BYTES="2000")
        text = self.build(env=env).read_text()
        diff = section(text, "Diff")
        self.assertIn("+small = 1", diff)
        self.assertNotIn("+one", diff)
        skipped = [line for line in text.splitlines() if line.startswith("Skipped (size cap): ")][0]
        self.assertEqual(skipped, "Skipped (size cap): z-big1.txt, z-big2.txt")
        self.assertNotIn("Skipped (generated)", text)

    def test_one_file_over_the_cap_alone_shows_its_head_as_truncated(self):
        self.write_state()
        git(self.wt, "reset", "-q", "--hard", self.base_sha)
        self.commit("z-big.txt", "one\n" * 600)
        diff = section(self.build(env=dict(self.env, LEAD_REVIEW_MAX_BYTES="2000")).read_text(), "Diff")
        self.assertIn("+one", diff)
        self.assertIn("Truncated (size cap): z-big.txt", diff)
        self.assertNotIn("Skipped (size cap)", diff)
        body = diff.split("```")[1]
        self.assertLessEqual(len(body.encode()), 2000)
        self.assertNotIn("one\n" * 600, body)  # the head, not the whole file

    def test_a_file_over_the_cap_is_skipped_and_a_later_one_is_shown(self):
        self.write_state()
        git(self.wt, "reset", "-q", "--hard", self.base_sha)
        self.commit("a-big.txt", "big\n" * 600)
        self.commit("z-small.py", "small = 1\n")
        diff = section(self.build(env=dict(self.env, LEAD_REVIEW_MAX_BYTES="2000")).read_text(), "Diff")
        self.assertIn("+small = 1", diff)
        self.assertNotIn("big\n", diff)
        self.assertIn("Skipped (size cap): a-big.txt", diff)
        self.assertNotIn("Truncated (size cap)", diff)

    def test_a_single_line_over_the_cap_still_shows_a_head(self):
        self.write_state()
        git(self.wt, "reset", "-q", "--hard", self.base_sha)
        self.commit("z-line.txt", "x" * 5000 + "\n")
        diff = section(self.build(env=dict(self.env, LEAD_REVIEW_MAX_BYTES="200")).read_text(), "Diff")
        self.assertIn("Truncated (size cap): z-line.txt", diff)
        body = diff.split("```")[1]
        self.assertTrue(body.strip())
        self.assertIn("z-line.txt", body)
        self.assertLessEqual(len(body.encode()), 200)

    def test_default_cap_and_env_parsing(self):
        self.assertEqual(review.DEFAULT_MAX_BYTES, 150_000)
        bare = {name: value for name, value in os.environ.items() if name != "LEAD_REVIEW_MAX_BYTES"}
        with unittest.mock.patch.dict(os.environ, bare, clear=True):
            self.assertEqual(review.max_bytes_from_env(), 150_000)
        with unittest.mock.patch.dict(os.environ, {"LEAD_REVIEW_MAX_BYTES": "5000"}):
            self.assertEqual(review.max_bytes_from_env(), 5000)
        for raw in ("0", "-5", "nonsense"):
            with unittest.mock.patch.dict(os.environ, {"LEAD_REVIEW_MAX_BYTES": raw}):
                self.assertEqual(review.max_bytes_from_env(), 150_000, raw)


class VerifySectionTests(PackCase):
    def store(self, *, ok: bool, head: str | None = None, reasons: tuple[str, ...] = ()) -> None:
        result = verify.VerifyResult(
            v=1,
            slug=self.slug,
            ok=ok,
            at=1.0,
            head=head or self.head,
            base=self.base_sha,
            ahead=2,
            dirty=0,
            kind="code",
            limited=False,
            outside=(),
            check=None,
            reasons=reasons,
        )
        verify.write_result(self.root, result)

    def test_not_verified_without_a_result(self):
        body = section(self.build().read_text(), "Verify")
        self.assertEqual(body.strip(), "not verified")

    def test_verified_shows_the_json(self):
        self.store(ok=True)
        body = section(self.build().read_text(), "Verify")
        lines = body.strip().splitlines()
        self.assertEqual(lines[0], "verified")
        self.assertIn('"slug": "api"', body)
        self.assertIn("```json", body)

    def test_failed_verify_names_its_first_reason(self):
        self.store(ok=False, reasons=("check failed (rc 3): boom",))
        lines = section(self.build().read_text(), "Verify").strip().splitlines()
        self.assertEqual(lines[0], "FAILED: check failed (rc 3): boom")

    def test_stale_result_for_another_head(self):
        self.store(ok=True, head="1" * 40)
        lines = section(self.build().read_text(), "Verify").strip().splitlines()
        self.assertEqual(lines[0], "stale: result is for 1111111")


class CheckResultsTests(PackCase):
    def header(self, check: str) -> dict:
        return {"slug": self.slug, "base": self.base_sha, "files": ["src/**", "notes/**"],
                "check": check, "blocked_by": [], "group": "", "role": "impl", "kind": "code"}

    def test_no_check_command_in_brief(self):
        body = section(self.build().read_text(), "Check results (run by lead, not by reviewer)")
        self.assertEqual(body.strip(), "no check command found in brief")

    def test_check_passes_and_output_is_shown(self):
        self.write_state(header=self.header("echo check-ok"))
        body = section(self.build().read_text(), "Check results (run by lead, not by reviewer)")
        self.assertIn("Command: `echo check-ok`", body)
        self.assertIn("Status: exit code 0", body)
        self.assertIn("check-ok", body)

    def test_failing_check_records_its_exit_code_and_output(self):
        self.write_state(header=self.header("echo bad-output; exit 4"))
        body = section(self.build().read_text(), "Check results (run by lead, not by reviewer)")
        self.assertIn("Status: exit code 4", body)
        self.assertIn("bad-output", body)

    def test_check_runs_in_the_worker_worktree(self):
        self.write_state(header=self.header("pwd"))
        body = section(self.build().read_text(), "Check results (run by lead, not by reviewer)")
        self.assertIn(str(self.wt), body)

    def test_output_tail_is_capped_at_120_lines(self):
        self.write_state(header=self.header("for i in $(seq 1 200); do echo line-$i; done"))
        body = section(self.build().read_text(), "Check results (run by lead, not by reviewer)")
        self.assertIn("line-200", body)
        self.assertNotIn("line-1\n", body)

    def test_existing_verify_result_for_the_same_head_is_reused_with_its_baseline(self):
        marker = Path(self.tmp.name) / "ran-check"
        cmd = f"touch {marker}; echo fresh-output; exit 3"
        self.write_state(header=self.header(cmd))
        verify.write_log(verify.log_path(self.root, self.slug), "from-verify-log\n3 problems\n")
        verify.write_result(
            self.root,
            verify.VerifyResult(
                v=1,
                slug=self.slug,
                ok=True,
                at=1.0,
                head=self.head,
                base=self.base_sha,
                ahead=2,
                dirty=0,
                kind="code",
                limited=False,
                outside=(),
                check=verify.CheckRun(cmd=cmd, rc=3, timed_out=False, secs=0.1, baseline=True),
                reasons=(),
            ),
        )
        body = section(self.build().read_text(), "Check results (run by lead, not by reviewer)")
        self.assertFalse(marker.exists(), "the check was re-run instead of reusing verify's result")
        self.assertIn("Command: `" + cmd + "`", body)
        self.assertIn("Status: exit code 3 (KNOWN-FAILING (baseline))", body)
        self.assertIn("from-verify-log", body)

    def test_a_stale_verify_result_for_another_head_runs_the_check_again(self):
        self.write_state(header=self.header("echo fresh-output"))
        verify.write_log(verify.log_path(self.root, self.slug), "stale-verify-log\n")
        verify.write_result(
            self.root,
            verify.VerifyResult(
                v=1, slug=self.slug, ok=True, at=1.0, head="1" * 40, base=self.base_sha,
                ahead=1, dirty=0, kind="code", limited=False, outside=(),
                check=verify.CheckRun(cmd="echo fresh-output", rc=0, timed_out=False, secs=0.1),
                reasons=(),
            ),
        )
        body = section(self.build().read_text(), "Check results (run by lead, not by reviewer)")
        self.assertIn("fresh-output", body)
        self.assertNotIn("stale-verify-log", body)

    def test_busy_verify_lock_skips_the_check_with_a_note(self):
        marker = Path(self.tmp.name) / "ran-check"
        cmd = f"touch {marker}; echo fresh-output"
        self.write_state(header=self.header(cmd))
        directory = self.root / "verify"
        directory.mkdir(parents=True)
        handle = os.open(directory / f"{self.slug}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, handle)
        fcntl.flock(handle, fcntl.LOCK_EX)
        body = section(self.build().read_text(), "Check results (run by lead, not by reviewer)")
        self.assertFalse(marker.exists())
        self.assertEqual(body.strip(), f"Command: `{cmd}`\nStatus: verify running")


class ErrorTests(PackCase):
    def run_slug(self, slug: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(SCRIPTS / "review-pack.sh"), slug, *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_no_state_is_one_line_naming_the_fix(self):
        out = self.run_slug("nope")
        self.assertEqual((out.returncode, out.stdout), (2, ""))
        self.assertEqual(out.stderr, "error: no worker state for 'nope'; check the slug (status.sh --all)\n")

    def test_missing_worktree_is_one_line_naming_the_fix(self):
        shutil.rmtree(self.wt)
        out = self.run_slug(self.slug)
        self.assertEqual((out.returncode, out.stdout), (2, ""))
        self.assertRegex(
            out.stderr,
            r"^error: worktree of 'api' is missing \(.*\); close\.sh api removes the stale registration\n$",
        )

    def test_bad_since_sha_is_one_line(self):
        out = self.run_slug(self.slug, "--since", "deadbeef")
        self.assertEqual((out.returncode, out.stdout), (2, ""))
        self.assertEqual(
            out.stderr,
            f"error: bad --since 'deadbeef': not a commit in {self.wt}; pass a sha from git log --oneline\n",
        )
        self.assertFalse(self.reviews.exists())

    def test_invalid_slug_is_refused(self):
        out = self.run_slug("../etc")
        self.assertEqual((out.returncode, out.stdout), (2, ""))
        self.assertEqual(out.stderr, "error: invalid slug '../etc'; kebab-case, max 16 chars\n")

    def test_a_malformed_brief_header_is_not_a_crash(self):
        bad = Path(self.tmp.name) / "bad-brief.md"
        bad.write_text("---\nslug: api\n", encoding="utf-8")
        self.write_state(brief=bad)
        path = self.build()
        body = section(path.read_text(), "Check results (run by lead, not by reviewer)")
        self.assertEqual(body.strip(), "no check command found in brief")


class GuardTests(PackCase):
    def test_real_reviews_dir_is_refused_in_a_test_run_and_nothing_is_written(self):
        real = statepath.real_state_root() / "reviews"
        env = dict(self.env, LEAD_REVIEWS_DIR=str(real), PI_LEAD_TEST="1")
        out = self.pack(env=env)
        self.assertEqual((out.returncode, out.stdout), (2, ""))
        self.assertIn("refuse:", out.stderr)
        self.assertEqual(len(out.stderr.strip().splitlines()), 1, out.stderr)
        self.assertFalse((real / self.slug / "pack-1.md").exists())


if __name__ == "__main__":
    unittest.main()
