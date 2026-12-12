"""review.py / review-pack.sh: the one file a reviewer reads for a slice."""

import _isolate  # noqa: F401  (first: it points every state dir at one temp dir)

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
SECTIONS = [
    "# Review package: api (pack 1)",
    "## Brief",
    "## Commits",
    "## Diff stat",
    "## Diff",
    "## Verify",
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
        (self.wt / "notes").mkdir()
        (self.wt / "notes" / "n.md").write_text("n\n")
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

    def write_state(self, *, fix: dict | None = None, brief: Path | None = None) -> None:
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
            "header": None,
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

    def test_since_is_not_labelled_as_a_fix_round(self):
        self.assertNotIn("fix round", self.build("--since", self.first).read_text())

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
