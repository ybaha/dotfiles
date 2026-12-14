"""Brief header: parse, validate, pin, glob_match and the `brief.py` CLI.

Run: cd tests && timeout 120 python3 -m unittest test_brief -v
"""
import _isolate  # noqa: F401  (first: sets PI_LEAD_TEST and temp state dirs)
import dataclasses
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
LIB = SKILL / "lib"
SCHEMAS = SKILL / "schemas"

sys.path.insert(0, str(LIB))
import brief  # noqa: E402

PINNED_SHA = "0123456789abcdef0123456789abcdef01234567"
GOOD = """---
slug: fix-parser
base: ""
files: [src/**, "tests/a b.py"]
check: "pytest -q"
blocked_by: [setup-db]
group: ""            # solo
role: impl
kind: code
---
body line one
body line two
"""


def with_fields(**overrides: str) -> str:
    """A valid code brief whose named header lines are replaced by the given raw text."""
    lines = GOOD.split("\n")
    for key, raw in overrides.items():
        for index, line in enumerate(lines):
            if line.startswith(f"{key}:"):
                lines[index] = f"{key}: {raw}"
                break
        else:
            raise AssertionError(f"{key} is not a header line of GOOD")
    return "\n".join(lines)


def parse_error(text: str) -> str:
    try:
        brief.parse(text)
    except brief.BriefError as err:
        return str(err)
    raise AssertionError("expected BriefError")


class ParseTests(unittest.TestCase):
    def test_parses_header_and_returns_the_body(self):
        header, body = brief.parse(GOOD)
        self.assertIsNotNone(header)
        assert header is not None
        self.assertEqual(header.slug, "fix-parser")
        self.assertEqual(header.base, "")
        self.assertEqual(header.files, ("src/**", "tests/a b.py"))
        self.assertEqual(header.check, "pytest -q")
        self.assertEqual(header.blocked_by, ("setup-db",))
        self.assertEqual(header.group, "")
        self.assertEqual(header.role, "impl")
        self.assertIs(header.kind, brief.Kind.CODE)
        self.assertEqual(body, "body line one\nbody line two\n")

    def test_body_is_empty_when_front_matter_closes_the_file(self):
        text = (
            '---\nslug: fix-parser\nbase: ""\nfiles: [src/**]\ncheck: make check\n'
            'blocked_by: []\ngroup: ""\nrole: impl\nkind: code\n---\n'
        )
        header, body = brief.parse(text)
        self.assertIsNotNone(header)
        self.assertEqual(body, "")

    def test_double_quotes_are_stripped_and_escaped_quote_kept(self):
        header, _ = brief.parse(with_fields(check='"grep -c \\"a b\\" file"'))
        assert header is not None
        self.assertEqual(header.check, 'grep -c "a b" file')

    def test_single_quotes_are_stripped(self):
        header, _ = brief.parse(with_fields(check="'echo hi'"))
        assert header is not None
        self.assertEqual(header.check, "echo hi")

    def test_hash_inside_quotes_is_part_of_the_value(self):
        header, _ = brief.parse(with_fields(check="'echo \"a # b\"'"))
        assert header is not None
        self.assertEqual(header.check, 'echo "a # b"')

    def test_trailing_comment_is_dropped_outside_quotes(self):
        header, _ = brief.parse(with_fields(check="pytest -q   # the cheap subset", files="[src/**]  # only src"))
        assert header is not None
        self.assertEqual(header.check, "pytest -q")
        self.assertEqual(header.files, ("src/**",))

    def test_flow_list_items_may_be_bare_or_quoted(self):
        header, _ = brief.parse(with_fields(files="[src/** , 'docs/a b.md',x.py]", blocked_by="[]"))
        assert header is not None
        self.assertEqual(header.files, ("src/**", "docs/a b.md", "x.py"))
        self.assertEqual(header.blocked_by, ())

    def test_empty_flow_list_and_blank_entries(self):
        header, _ = brief.parse(with_fields(blocked_by="[ ]"))
        assert header is not None
        self.assertEqual(header.blocked_by, ())

    def test_blank_lines_and_full_line_comments_are_allowed(self):
        text = GOOD.replace("role: impl", "# the role\n\nrole: impl")
        header, _ = brief.parse(text)
        assert header is not None
        self.assertEqual(header.role, "impl")

    def test_research_kind_may_leave_files_and_check_empty(self):
        header, _ = brief.parse(with_fields(kind="research", files="[]", check='""'))
        assert header is not None
        self.assertIs(header.kind, brief.Kind.RESEARCH)
        self.assertEqual(header.files, ())
        self.assertEqual(header.check, "")

    def test_review_kind_may_leave_files_and_check_empty(self):
        header, _ = brief.parse(with_fields(kind="review", files="[]", check='""'))
        assert header is not None
        self.assertIs(header.kind, brief.Kind.REVIEW)
        self.assertEqual(header.files, ())
        self.assertEqual(header.check, "")

    def test_a_brief_without_front_matter_is_returned_unchanged(self):
        text = "# Work order\n\nRead this.\n"
        self.assertEqual(brief.parse(text), (None, text))

    def test_front_matter_must_start_on_the_first_line(self):
        text = "\n" + GOOD
        self.assertEqual(brief.parse(text), (None, text))

    def test_unknown_key(self):
        message = parse_error(GOOD.replace("role: impl", "role: impl\nfile: src/x"))
        self.assertEqual(
            message,
            "brief header: unknown key 'file'; allowed: slug, base, files, check, blocked_by, group, role, kind",
        )

    def test_duplicate_key(self):
        message = parse_error(GOOD.replace("role: impl", "role: impl\nrole: review"))
        self.assertIn("duplicate key 'role'", message)

    def test_missing_key(self):
        message = parse_error(GOOD.replace("blocked_by: [setup-db]\n", ""))
        self.assertIn("missing key 'blocked_by'", message)
        self.assertIn("blocked_by: []", message)

    def test_unterminated_front_matter(self):
        text = (
            '---\nslug: fix-parser\nbase: ""\nfiles: [src/**]\ncheck: make check\n'
            "role: impl\nkind: code\n"
        )
        self.assertIn("front matter is not closed", parse_error(text))

    def test_line_without_a_colon(self):
        message = parse_error(GOOD.replace("role: impl", "role impl"))
        self.assertIn("is not 'key: value'", message)

    def test_unclosed_quote(self):
        self.assertIn("never closes it", parse_error(with_fields(check='"pytest -q')))

    def test_unclosed_flow_list(self):
        self.assertIn("never closes it", parse_error(with_fields(files="[src/**")))

    def test_every_error_is_one_line_starting_with_the_prefix(self):
        broken = [
            GOOD.replace("role: impl", "role: impl\nfile: src/x"),
            GOOD.replace("role: impl", "role: impl\nrole: review"),
            GOOD.replace("blocked_by: [setup-db]\n", ""),
            GOOD.replace("---\nbody line one", "body line one"),
            "---\nslug: fix-parser\nrole: impl\n",
            GOOD.replace("role: impl", "role impl"),
            with_fields(check='"pytest -q'),
            with_fields(files="[src/**"),
            with_fields(kind="docs"),
            with_fields(slug="Not A Slug"),
            with_fields(base="master"),
            with_fields(files="[/etc/passwd]"),
            with_fields(files="[../outside]"),
            with_fields(files="[]"),
            with_fields(check='""'),
            with_fields(blocked_by="[fix-parser]"),
            with_fields(blocked_by="[Bad Slug]"),
            with_fields(group="Bad Group"),
        ]
        for text in broken:
            with self.subTest(text=text):
                message = parse_error(text)
                self.assertTrue(message.startswith("brief header: "), message)
                self.assertNotIn("\n", message)


class ValidationTests(unittest.TestCase):
    def test_slug_must_be_kebab_case(self):
        self.assertIn("slug 'Not A Slug' is not kebab-case", parse_error(with_fields(slug="Not A Slug")))

    def test_slug_must_fit_sixteen_characters(self):
        self.assertIn("is not kebab-case", parse_error(with_fields(slug="a" * 17)))

    def test_base_must_be_a_sha_or_empty(self):
        self.assertIn("is not a commit sha", parse_error(with_fields(base="master")))

    def test_base_may_be_a_pinned_sha(self):
        header, _ = brief.parse(with_fields(base=f'"{PINNED_SHA}"'))
        assert header is not None
        self.assertEqual(header.base, PINNED_SHA)

    def test_kind_must_be_one_of_the_known_kinds(self):
        self.assertIn("is not one of code, research, review", parse_error(with_fields(kind="docs")))

    def test_code_needs_files(self):
        self.assertEqual(
            parse_error(with_fields(files="[]")),
            "brief header: files is empty; list the globs this worker may touch (files: [src/x/**])",
        )

    def test_research_and_review_need_no_files(self):
        for kind in ("research", "review"):
            with self.subTest(kind=kind):
                header, _ = brief.parse(with_fields(kind=kind, files="[]", check='""'))
                assert header is not None
                self.assertEqual(header.files, ())

    def test_code_needs_check(self):
        self.assertIn("check is empty", parse_error(with_fields(check='""')))

    def test_files_must_be_relative(self):
        self.assertIn("is absolute", parse_error(with_fields(files="[/etc/passwd]")))

    def test_files_must_not_escape_the_worktree(self):
        self.assertIn("contains '..'", parse_error(with_fields(files="[src/../../x]")))

    def test_blocked_by_items_are_slugs(self):
        self.assertIn("is not a kebab-case slug", parse_error(with_fields(blocked_by="[Bad Slug]")))

    def test_blocked_by_may_not_list_itself(self):
        self.assertIn("a worker cannot block itself", parse_error(with_fields(blocked_by="[fix-parser]")))

    def test_group_shape(self):
        self.assertIn("is not lowercase a-z0-9_-", parse_error(with_fields(group="Bad Group")))

    def test_group_may_be_empty(self):
        header, _ = brief.parse(GOOD)
        assert header is not None
        self.assertEqual(header.group, "")

    def test_role_must_come_from_the_roles_file(self):
        header, _ = brief.parse(with_fields(role="wizard"))
        assert header is not None
        with self.assertRaises(brief.BriefError) as caught:
            brief.validate_for_spawn(header, None, {"impl", "mech"})
        self.assertIn("role 'wizard' is not in roles.conf", str(caught.exception))

    def test_role_may_be_empty(self):
        header, _ = brief.parse(with_fields(role='""'))
        assert header is not None
        brief.validate_for_spawn(header, "fix-parser", {"impl"})

    def test_validate_for_spawn_compares_the_slug(self):
        header, _ = brief.parse(GOOD)
        assert header is not None
        with self.assertRaises(brief.BriefError) as caught:
            brief.validate_for_spawn(header, "other-slug", None)
        self.assertEqual(
            str(caught.exception),
            "brief header: slug 'fix-parser' does not match --slug 'other-slug'; make them equal",
        )

    def test_validate_for_spawn_without_a_slug_or_roles_passes(self):
        header, _ = brief.parse(GOOD)
        assert header is not None
        brief.validate_for_spawn(header, None, None)

    def test_read_roles_takes_the_first_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "roles.conf"
            path.write_text(
                "# comment\n\nimpl   opencode-go/x:high\nmech minimax/y:medium  # inline\n", encoding="utf-8"
            )
            self.assertEqual(brief.read_roles(path), {"impl", "mech"})


class PinTests(unittest.TestCase):
    def test_pin_sets_base_and_keeps_every_other_byte(self):
        pinned = brief.pin(GOOD, PINNED_SHA)
        self.assertIn(f"base: {PINNED_SHA}\n", pinned)
        before = GOOD.split("\n")
        after = pinned.split("\n")
        self.assertEqual(len(before), len(after))
        changed = [index for index, (old, new) in enumerate(zip(before, after)) if old != new]
        self.assertEqual([before[index] for index in changed], ['base: ""'])

    def test_pinned_text_round_trips_through_parse(self):
        header, body = brief.parse(brief.pin(GOOD, PINNED_SHA))
        assert header is not None
        self.assertEqual(header.base, PINNED_SHA)
        self.assertEqual(body, "body line one\nbody line two\n")

    def test_pin_replaces_an_existing_sha(self):
        twice = brief.pin(brief.pin(GOOD, PINNED_SHA), "f" * 40)
        header, _ = brief.parse(twice)
        assert header is not None
        self.assertEqual(header.base, "f" * 40)

    def test_pin_leaves_a_brief_without_a_header_unchanged(self):
        text = "# no header here\n"
        self.assertEqual(brief.pin(text, PINNED_SHA), text)

    def test_pin_rejects_a_non_sha(self):
        with self.assertRaises(brief.BriefError):
            brief.pin(GOOD, "master")

    def test_pin_keeps_crlf_line_endings(self):
        crlf = GOOD.replace("\n", "\r\n")
        pinned = brief.pin(crlf, PINNED_SHA)
        self.assertEqual(pinned, crlf.replace('base: ""', f"base: {PINNED_SHA}"))
        before = crlf.split("\n")
        after = pinned.split("\n")
        changed = [index for index, (old, new) in enumerate(zip(before, after)) if old != new]
        self.assertEqual([before[index] for index in changed], ['base: ""\r'])
        for line in after[:-1]:
            self.assertTrue(line.endswith("\r"), f"a CRLF line lost its \\r: {line!r}")


class WhereSectionTests(unittest.TestCase):
    """C: pin adds the worktree / main-checkout section, once, after the header."""

    WT = "/home/baha/.herdr/worktrees/dotfiles/fix-parser"
    MAIN = "/home/baha/code/dotfiles"
    BRANCH = "worktree/fix-parser"

    def pinned(self, text: str = GOOD) -> str:
        return brief.pin(text, PINNED_SHA, worktree=self.WT, main=self.MAIN, branch=self.BRANCH)

    def test_section_follows_the_header_and_names_both_paths(self):
        pinned = self.pinned()
        lines = pinned.split("\n")
        closing = lines.index("---", 1)
        self.assertEqual(lines[closing + 2], brief.WHERE_MARKER)
        self.assertLess(pinned.index(brief.WHERE_MARKER), pinned.index("body line one"))
        self.assertIn(f"Your worktree: `{self.WT}` (branch `{self.BRANCH}`)", pinned)
        self.assertIn(f"The main checkout `{self.MAIN}` is read-only for you", pinned)
        self.assertIn("never create, edit or delete anything in it", pinned)
        self.assertIn("change the same relative path inside your worktree instead", pinned)

    def test_the_header_still_parses_and_the_base_is_pinned(self):
        header, body = brief.parse(self.pinned())
        assert header is not None
        self.assertEqual(header.base, PINNED_SHA)
        self.assertTrue(body.startswith("\n" + brief.WHERE_MARKER + "\n"), body)

    def test_pinning_twice_keeps_one_section(self):
        once = self.pinned()
        self.assertEqual(self.pinned(once), once)
        self.assertEqual(brief.pin(once, PINNED_SHA, worktree=self.WT, main=self.MAIN,
                                   branch=self.BRANCH).count(brief.WHERE_MARKER), 1)

    def test_a_respawn_with_another_worktree_replaces_the_paths(self):
        other = "/home/baha/.herdr/worktrees/other-repo/fix-parser"
        again = brief.pin(self.pinned(), "f" * 40, worktree=other, main=self.MAIN, branch=self.BRANCH)
        self.assertEqual(again.count(brief.WHERE_MARKER), 1)
        self.assertIn(other, again)
        self.assertNotIn(self.WT, again)

    def test_a_brief_without_a_header_gets_the_section_first(self):
        text = "# no header here\nbody\n"
        pinned = brief.pin(text, PINNED_SHA, worktree=self.WT, main=self.MAIN, branch=self.BRANCH)
        self.assertTrue(pinned.startswith(brief.WHERE_MARKER + "\n"), pinned)
        self.assertTrue(pinned.endswith("# no header here\nbody\n"), pinned)
        self.assertEqual(brief.pin(pinned, PINNED_SHA, worktree=self.WT, main=self.MAIN,
                                   branch=self.BRANCH), pinned)

    def test_a_crlf_brief_gets_a_crlf_section_and_stays_crlf(self):
        crlf = GOOD.replace("\n", "\r\n")
        pinned = brief.pin(crlf, PINNED_SHA, worktree=self.WT, main=self.MAIN, branch=self.BRANCH)
        self.assertNotIn("\n", pinned.replace("\r\n", ""))
        self.assertEqual(pinned.count(brief.WHERE_MARKER), 1)
        self.assertEqual(brief.pin(pinned, PINNED_SHA, worktree=self.WT, main=self.MAIN,
                                   branch=self.BRANCH), pinned)

    def test_without_the_new_arguments_nothing_is_added(self):
        self.assertNotIn(brief.WHERE_MARKER, brief.pin(GOOD, PINNED_SHA))

    def test_partial_arguments_add_nothing_extra(self):
        pinned = brief.pin(GOOD, PINNED_SHA, worktree=self.WT)
        self.assertNotIn(brief.WHERE_MARKER, pinned)


class GlobMatchTests(unittest.TestCase):
    def test_documented_cases(self):
        cases = [
            ("src/a/b.py", "src/**", True),
            ("src/x.py", "src/**/*.py", True),
            ("src/a/x.py", "src/**/*.py", True),
            ("README.md", "*.md", True),
            ("docs/a.md", "*.md", False),
            ("src/x.py", "src/*.py", True),
            ("src/a/x.py", "src/*.py", False),
            ("a/b/c/d.txt", "a/**/d.txt", True),
            ("a/d.txt", "a/**/d.txt", True),
            ("ab.py", "??.py", True),
            ("x.py", "??.py", False),
            ("x.py", "???", False),
            ("src/a/b.py", "**", True),
            ("deep/a/b/c.md", "**/*.md", True),
            ("README.md", "**/*.md", True),
            ("src/a.py", "src/a.py", True),
            ("src/a.py", "src/b.py", False),
            ("tests/a b.py", "tests/a b.py", True),
            ("src/a+b.py", "src/a+b.py", True),
            ("src/a+b.py", "src/ab.py", False),
            (".github/workflows/ci.yml", ".github/**", True),
        ]
        for path, pattern, expected in cases:
            with self.subTest(path=path, pattern=pattern):
                self.assertIs(brief.glob_match(path, pattern), expected)


class SchemaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.schema = json.loads((SCHEMAS / "brief-header.v1.json").read_text(encoding="utf-8"))

    def test_schema_properties_match_the_dataclass_fields(self):
        fields = [field.name for field in dataclasses.fields(brief.BriefHeader)]
        self.assertEqual(list(self.schema["properties"]), fields)
        self.assertEqual(self.schema["required"], fields)

    def test_schema_closes_the_object(self):
        self.assertIs(self.schema["additionalProperties"], False)
        self.assertEqual(self.schema["$schema"], "https://json-schema.org/draft/2020-12/schema")

    def test_kind_enum_matches_the_dataclass(self):
        self.assertEqual(self.schema["properties"]["kind"]["enum"], [kind.value for kind in brief.Kind])
        self.assertIn("review", self.schema["properties"]["kind"]["enum"])

    def test_only_code_requires_files_and_check(self):
        required = self.schema["allOf"][0]
        self.assertEqual(required["if"], {"properties": {"kind": {"const": "code"}}})
        self.assertEqual(sorted(required["then"]["properties"]), ["check", "files"])

    def test_files_item_pattern_agrees_with_the_code(self):
        pattern = self.schema["properties"]["files"]["items"]["pattern"]
        cases = {
            "src/**": True,
            "src/x.py": True,
            "docs/a b.md": True,
            "/etc/passwd": False,
            "~/secrets": False,
            "../outside": False,
            "src/../../x": False,
            "a/../b": False,
        }
        for item, allowed in cases.items():
            with self.subTest(item=item):
                self.assertIs(re.fullmatch(pattern, item) is not None, allowed, item)
                try:
                    brief.parse(with_fields(files=f"[{item}]"))
                except brief.BriefError as err:
                    self.assertFalse(allowed, f"the schema allows {item} but brief.py rejects it: {err}")
                else:
                    self.assertTrue(allowed, f"brief.py allows {item} but the schema rejects it")

    def test_to_dict_matches_the_schema_constraints(self):
        header, _ = brief.parse(brief.pin(GOOD, PINNED_SHA))
        assert header is not None
        data = brief.to_dict(header)
        self.assertEqual(list(data), list(self.schema["properties"]))
        properties = self.schema["properties"]
        for key in ("slug", "base", "check", "group", "role"):
            value = data[key]
            self.assertIsInstance(value, str, key)
            if "pattern" in properties[key]:
                self.assertRegex(value, properties[key]["pattern"], key)
            if "maxLength" in properties[key]:
                self.assertLessEqual(len(value), properties[key]["maxLength"], key)
        for key in ("files", "blocked_by"):
            value = data[key]
            self.assertIsInstance(value, list, key)
            for item in value:
                self.assertIsInstance(item, str, key)
                self.assertRegex(item, properties[key]["items"]["pattern"], key)
        self.assertIn(data["kind"], properties["kind"]["enum"])
        self.assertEqual(properties["kind"]["enum"], [kind.value for kind in brief.Kind])


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="lead-brief-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def write(self, name: str, text: str) -> Path:
        path = self.tmp / name
        path.write_text(text, encoding="utf-8")
        return path

    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(LIB / "brief.py"), *args],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=str(HERE),
        )

    def test_check_prints_compact_json(self):
        result = self.run_cli("check", str(self.write("brief.md", GOOD)), "--slug", "fix-parser")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertNotIn("\n", result.stdout.strip())
        self.assertEqual(json.loads(result.stdout)["slug"], "fix-parser")
        self.assertEqual(json.loads(result.stdout)["kind"], "code")

    def test_check_prints_null_without_a_header(self):
        result = self.run_cli("check", str(self.write("plain.md", "# no header\n")))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "null")

    def test_check_reports_one_error_line_and_exits_two(self):
        bad = self.write("bad.md", GOOD.replace("role: impl", "role: impl\nfile: src/x"))
        result = self.run_cli("check", str(bad), "--slug", "fix-parser")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertEqual(
            result.stderr.strip(),
            "error: brief header: unknown key 'file'; allowed: slug, base, files, check, blocked_by, group, role, kind",
        )

    def test_check_reports_a_non_utf8_brief_in_one_line(self):
        path = self.tmp / "latin1.md"
        path.write_bytes(GOOD.encode("utf-8") + b"caf\xe9\n")
        result = self.run_cli("check", str(path))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertEqual(
            result.stderr.strip(),
            f"error: brief header: {path} is not UTF-8 text; save it as UTF-8",
        )

    def test_pin_reports_a_non_utf8_brief_and_writes_nothing(self):
        path = self.tmp / "latin1.md"
        path.write_bytes(b"---\nslug: fix-parser\nbase: \"\"\ncaf\xe9\n---\n")
        out = self.tmp / "briefs" / "latin1.md"
        result = self.run_cli("pin", str(path), "--base", PINNED_SHA, "--out", str(out))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(
            result.stderr.strip(),
            f"error: brief header: {path} is not UTF-8 text; save it as UTF-8",
        )
        self.assertFalse(out.exists())

    def test_check_uses_the_slug_and_roles_arguments(self):
        path = self.write("brief.md", GOOD)
        mismatch = self.run_cli("check", str(path), "--slug", "other-slug")
        self.assertEqual(mismatch.returncode, 2)
        self.assertIn("does not match --slug 'other-slug'", mismatch.stderr)
        roles = self.tmp / "roles.conf"
        roles.write_text("impl model\n", encoding="utf-8")
        ok = self.run_cli("check", str(path), "--slug", "fix-parser", "--roles", str(roles))
        self.assertEqual(ok.returncode, 0, ok.stderr)

        wizard = self.write("wizard.md", with_fields(role="wizard"))
        refused = self.run_cli("check", str(wizard), "--roles", str(roles))
        self.assertEqual(refused.returncode, 2)
        self.assertIn("role 'wizard' is not in roles.conf", refused.stderr)

    def test_check_on_a_missing_file_exits_two(self):
        result = self.run_cli("check", str(self.tmp / "absent.md"))
        self.assertEqual(result.returncode, 2)
        self.assertTrue(result.stderr.startswith("error: "))

    def test_pin_cli_writes_the_where_you_work_section(self):
        source = self.write("brief.md", GOOD)
        out = self.tmp / "state" / "briefs" / "fix-parser.md"
        result = self.run_cli("pin", str(source), "--base", PINNED_SHA, "--out", str(out),
                              "--worktree", "/wt/fix-parser", "--main", "/repo", "--branch", "worktree/fix-parser")
        self.assertEqual(result.returncode, 0, result.stderr)
        pinned = out.read_text(encoding="utf-8")
        self.assertEqual(pinned, brief.pin(GOOD, PINNED_SHA, worktree="/wt/fix-parser", main="/repo",
                                           branch="worktree/fix-parser"))
        self.assertIn("Your worktree: `/wt/fix-parser`", pinned)

    def test_pin_cli_refuses_half_of_the_where_you_work_arguments(self):
        source = self.write("brief.md", GOOD)
        out = self.tmp / "state" / "briefs" / "fix-parser.md"
        result = self.run_cli("pin", str(source), "--base", PINNED_SHA, "--out", str(out),
                              "--worktree", "/wt/fix-parser")
        self.assertEqual(result.returncode, 2)
        self.assertIn("go together", result.stderr)
        self.assertFalse(out.exists())

    def test_pin_writes_the_pinned_brief_and_prints_the_path(self):
        source = self.write("brief.md", GOOD)
        out = self.tmp / "state" / "briefs" / "fix-parser.md"
        result = self.run_cli("pin", str(source), "--base", PINNED_SHA, "--out", str(out))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(out))
        pinned = out.read_text(encoding="utf-8")
        self.assertIn(f"base: {PINNED_SHA}", pinned)
        self.assertEqual(pinned, brief.pin(GOOD, PINNED_SHA))
        self.assertEqual(sorted(path.name for path in out.parent.iterdir()), ["fix-parser.md"])

    def test_pin_keeps_crlf_bytes_of_a_crlf_brief(self):
        crlf = GOOD.replace("\n", "\r\n")
        source = self.tmp / "crlf.md"
        source.write_bytes(crlf.encode("utf-8"))
        out = self.tmp / "briefs" / "crlf.md"
        result = self.run_cli("pin", str(source), "--base", PINNED_SHA, "--out", str(out))
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = crlf.replace('base: ""', f"base: {PINNED_SHA}").encode("utf-8")
        self.assertEqual(out.read_bytes(), expected)

    def test_pin_copies_a_header_less_brief_unchanged(self):
        source = self.write("plain.md", "# no header\n")
        out = self.tmp / "briefs" / "plain.md"
        result = self.run_cli("pin", str(source), "--base", PINNED_SHA, "--out", str(out))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(out.read_text(encoding="utf-8"), "# no header\n")

    def test_pin_refuses_a_bad_base(self):
        source = self.write("brief.md", GOOD)
        out = self.tmp / "briefs" / "x.md"
        result = self.run_cli("pin", str(source), "--base", "not-a-sha", "--out", str(out))
        self.assertEqual(result.returncode, 2)
        self.assertTrue(result.stderr.startswith("error: brief header: "))
        self.assertFalse(out.exists())


class TemplateTests(unittest.TestCase):
    def test_the_worker_template_carries_every_header_key(self):
        text = (SKILL / "templates" / "worker-brief.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"), "the template must open with the front matter")
        for key in brief.KEYS:
            self.assertRegex(text, rf"(?m)^{key}:", f"template is missing the {key} key")
        self.assertIn("Do not spawn your own sub-workers, worktrees or reviewer agents", text)
        self.assertIn("first run one command that reproduces the failure", text)


if __name__ == "__main__":
    unittest.main()
