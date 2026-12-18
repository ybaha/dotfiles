"""fix.sh: one fix round per call, escalation by round, park after four.

Rounds 1-2 message the worker through tell.sh (never the lw-<slug> watcher). Round 3 hands
the same branch to impl-sonnet and round 4 to complex through ``spawn.sh --respawn``; round
5 parks the worker, adds a ledger ``need`` and emits the ``failed`` event that wakes the lead.

``hc`` and ``pi`` are fakes on PATH; ``LEAD_SPAWN_SH`` points at a fake spawner that logs its
argv, except in the tests that run the real ``spawn.sh --respawn``. State dirs are temp
(``_isolate``) and every worktree is a real git worktree, because a round records its HEAD.

Run: cd tests && timeout 300 python3 -m unittest test_fix -v
"""
import _isolate  # noqa: F401  (first: sets PI_LEAD_TEST and temp state dirs)
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
SCRIPTS = SKILL / "scripts"

SLUG = "fix"

FAKE_HC = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

root = Path(os.environ["FAKE_HC_DIR"])
terms = root / "terms"
terms.mkdir(parents=True, exist_ok=True)
args = sys.argv[1:]
with (root / "calls.jsonl").open("a") as handle:
    handle.write(json.dumps(args) + "\\n")


def infos():
    return [json.loads(path.read_text()) for path in sorted(terms.glob("*.json"))]


def store(info):
    (terms / (info["name"] + ".json")).write_text(json.dumps(info))


def find(target):
    for info in infos():
        if target in (info.get("address"), info.get("name")):
            return info
    return None


def flag(name):
    return args[args.index(name) + 1]


def next_address():
    used = [int(i["address"][1:]) for i in infos()
            if i.get("address", "").startswith("t") and i["address"][1:].isdigit()]
    return "t%d" % (max(used + [49]) + 1)


cmd = args[0] if args else ""
if cmd == "ls":
    if os.environ.get("FAKE_HC_LS_FAIL"):
        print("hc: inventory unavailable", file=sys.stderr)
        sys.exit(1)
    # like the real hc ls: no labels
    print(json.dumps({"terminals": [{k: v for k, v in i.items() if k != "labels"} for i in infos()]}))
elif cmd == "get":
    if os.environ.get("FAKE_HC_GET_FAIL"):
        print("hc: daemon unreachable", file=sys.stderr)
        sys.exit(1)
    info = find(args[1])
    if not info:
        sys.exit(3)
    print(json.dumps(info))
elif cmd == "send":
    if os.environ.get("FAKE_HC_SEND_FAIL"):
        print("send failed: terminal is not accepting input", file=sys.stderr)
        sys.exit(1)
    rest = args[1:]
    if "--" in rest:
        rest = [item for item in rest if item != "--"]
    elif len(rest) > 1 and rest[1].startswith("-"):
        print("error: unexpected argument '%s' found" % rest[1], file=sys.stderr)
        sys.exit(2)
    with (root / "sends.jsonl").open("a") as handle:
        handle.write(json.dumps({"address": rest[0], "text": rest[1]}) + "\\n")
    # A send that lands starts a turn: spawn.sh checks this before trusting a delivery.
    info = find(rest[0])
    if info is not None:
        info["status"]["state"] = "working"
        info["turn"] = info.get("turn", 0) + 1
        store(info)
    print("{}")
elif cmd == "run":
    labels = dict(args[i + 1].split("=", 1) for i, a in enumerate(args) if a == "--label")
    info = {"address": next_address(), "name": flag("--name"), "cwd": flag("--cwd"),
            "labels": labels, "state": "live", "status": {"app": "pi", "state": "idle"}}
    store(info)
    print(json.dumps({"address": info["address"]}))
elif cmd == "kill":
    info = find(args[1])
    if info:
        info["state"] = "killed"
        store(info)
    print("{}")
elif cmd == "rm":
    info = find(args[1])
    if info:
        (terms / (info["name"] + ".json")).unlink()
    print("{}")
elif cmd == "wait":
    print("{}")
else:
    sys.exit(99)
'''

FAKE_PI = "#!/bin/sh\nexit 0\n"

# Stands in for scripts/spawn.sh: records the argv a respawn round would use.
FAKE_SPAWN = '''#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_SPAWN_LOG"], "a") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\\n")
if os.environ.get("FAKE_SPAWN_FAIL"):
    print("refuse: worktree is missing; --respawn needs the existing worktree", file=sys.stderr)
    sys.exit(1)
'''

# Stands in for the state merge a real ``spawn.sh --respawn`` does before it prompts: the new
# terminal, role, model and header land in the file fix.sh re-reads. FAKE_SPAWN_RC then makes it
# fail like a respawn whose prompt never landed.
FAKE_SPAWN_STATE = '''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
root = Path(os.environ["WORKTREE_WATCHERS_DIR"])
slug = args[args.index("--slug") + 1]
role = args[args.index("--role") + 1]
path = root / f"{slug}.json"
state = json.loads(path.read_text())
state.update({"terminal": "t77", "spawnedAt": "2025-02-02T00:00:00Z",
              "respawnedAt": "2025-02-02T00:00:00Z", "role": role,
              "model": "fake/merged:high", "brief": str(path.parent / "briefs" / f"{slug}.md"),
              "header": {"slug": slug, "base": state.get("baseSha")}})
path.write_text(json.dumps(state))
with open(os.environ["FAKE_SPAWN_LOG"], "a") as handle:
    handle.write(json.dumps(args) + "\\n")
if os.environ.get("FAKE_SPAWN_RC"):
    print("error: worker not ready (status: {}); inspect hc read t77 before sending its brief",
          file=sys.stderr)
    sys.exit(int(os.environ["FAKE_SPAWN_RC"]))
'''

PINNED_BRIEF = """---
slug: fix
base: ""
files: [src/**]
check: "true"
blocked_by: []
group: ""
role: impl
kind: code
---
Authored body line one
Authored body line two
"""

FINDINGS = """- P1 src/parser.py:9 the lexer drops the last token
- P2 src/parser.py:31 add a test for the dropped token
"""


def make_executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o700)


class FixTestCase(unittest.TestCase):
    """One worker on a real git worktree, fakes for hc/pi/spawn, temp state dirs."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="lead-fix-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        make_executable(self.bin / "hc", FAKE_HC)
        make_executable(self.bin / "pi", FAKE_PI)
        self.spawn_log = self.root / "spawn.jsonl"
        make_executable(self.bin / "fake-spawn", FAKE_SPAWN)

        self.terms = self.root / "terms"
        self.terms.mkdir()
        self.state = self.root / "state"
        self.state.mkdir()
        self.reviews = self.root / "reviews"
        self.ledger_dir = self.root / "ledger"
        self.home = self.root / "home"

        self.env = dict(
            os.environ,
            HOME=str(self.home),
            PATH=str(self.bin) + os.pathsep + os.environ["PATH"],
            PI_LEAD_TEST="1",
            FAKE_HC_DIR=str(self.root),
            FAKE_SPAWN_LOG=str(self.spawn_log),
            WORKTREE_WATCHERS_DIR=str(self.state),
            LEDGER_DIR=str(self.ledger_dir),
            LEAD_PLANS_DIR=str(self.root / "plans"),
            LEAD_REVIEWS_DIR=str(self.reviews),
            LEAD_LESSONS_DIR=str(self.root / "lessons"),
            LEAD_SPAWN_SH=str(self.bin / "fake-spawn"),
            LEAD_OC_FALLBACK="0",
            LEAD_VERIFY_AUTO="0",
            HC_TERMINAL_ID="",
        )

        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-b", "master")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        (self.repo / "README").write_text("base\n", encoding="utf-8")
        self.git("add", "README")
        self.git("commit", "-m", "base")
        self.base_sha = self.git("rev-parse", "HEAD")
        self.worktree = self.root / "worktrees" / SLUG
        self.git("worktree", "add", "-b", f"worktree/{SLUG}", str(self.worktree), self.base_sha)
        # master moves on: a respawn that re-resolved the base would pin the new head instead.
        (self.repo / "README").write_text("later\n", encoding="utf-8")
        self.git("commit", "-am", "later")
        self.master_sha = self.git("rev-parse", "HEAD")
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.worktree), self.base_sha)

        self.pinned = self.state / "briefs" / f"{SLUG}.md"
        self.pinned.parent.mkdir(parents=True)
        self.pinned.write_text(PINNED_BRIEF, encoding="utf-8")
        self.findings = self.root / "findings.md"
        self.findings.write_text(FINDINGS, encoding="utf-8")

        self.write_state()
        self.worker_terminal()

    # --- fixtures ---
    def git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(
            ["git", "-C", str(cwd or self.repo), *args],
            capture_output=True, text=True, check=True, timeout=30,
        ).stdout.strip()

    def state_file(self) -> Path:
        return self.state / f"{SLUG}.json"

    def write_state(self, **extra: object) -> None:
        data = {
            "slug": SLUG,
            "terminal": "t42",
            "worktreePath": str(self.worktree),
            "base": "master",
            "repoRoot": str(self.repo),
            "space": SLUG,
            "spawnedAt": "2025-01-01T00:00:00Z",
            "lead": {"terminal": "t1", "cwd": str(self.repo)},
            "group": "quality",
            "next": False,
            "baseSha": self.base_sha,
            "brief": str(self.pinned),
            "header": {"slug": SLUG, "base": self.base_sha, "files": ["src/**"],
                       "check": "true", "blocked_by": [], "group": None,
                       "role": "impl", "kind": "code"},
            "role": "impl",
            "model": "opencode-go/deepseek-v4.1-flash:medium",
        }
        data.update(extra)
        self.state_file().write_text(json.dumps(data), encoding="utf-8")

    def worker_terminal(self, **override: object) -> None:
        override.setdefault("labels", {"dotfiles.worker": SLUG})
        self.terminal(name=SLUG, address="t42", **override)

    def terminal(self, name: str, address: str, app: str = "pi", state: str = "live",
                 labels: dict[str, str] | None = None, cwd: Path | None = None) -> None:
        info = {"address": address, "name": name, "cwd": str(cwd or self.worktree),
                "labels": labels if labels is not None else {},
                "state": state, "status": {"app": app, "state": "idle"}}
        (self.terms / f"{name}.json").write_text(json.dumps(info), encoding="utf-8")

    # --- helpers ---
    def fix(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str(SCRIPTS / "fix.sh"), *args], cwd=str(self.root),
                              env=env or self.env, capture_output=True, text=True, timeout=120)

    def spawn(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str(SCRIPTS / "spawn.sh"), *args], cwd=str(self.repo),
                              env=env or self.env, capture_output=True, text=True, timeout=120)

    def fix_round(self, *extra: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return self.fix(SLUG, str(self.findings), *extra, env=env)

    def use_spawner(self, name: str, text: str, **extra: str) -> dict[str, str]:
        """Env whose LEAD_SPAWN_SH is another fake spawner, e.g. one that merges into the state."""
        path = self.bin / name
        make_executable(path, text)
        return dict(self.env, LEAD_SPAWN_SH=str(path), **extra)

    def state_data(self) -> dict:
        return json.loads(self.state_file().read_text(encoding="utf-8"))

    def sends(self) -> list[dict]:
        path = self.root / "sends.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def calls(self, command: str | None = None) -> list[list[str]]:
        path = self.root / "calls.jsonl"
        if not path.exists():
            return []
        parsed = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        return [call for call in parsed if command is None or call[0] == command]

    def spawns(self) -> list[list[str]]:
        if not self.spawn_log.exists():
            return []
        return [json.loads(line) for line in self.spawn_log.read_text(encoding="utf-8").splitlines()]

    def inbox(self) -> list[dict]:
        path = self.state / "inbox" / f"{SLUG}.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def review_file(self, name: str) -> Path:
        return self.reviews / SLUG / name

    def assert_one_error(self, result: subprocess.CompletedProcess[str], code: int) -> str:
        self.assertEqual(result.returncode, code, result.stderr)
        lines = [line for line in result.stderr.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, result.stderr)
        return lines[0]


class RoundsOneAndTwoTests(FixTestCase):
    def test_round_one_messages_the_worker_and_records_the_round(self) -> None:
        # A live watcher sits next to the worker (the incident worth never repeating).
        self.terminal("lw-fix", "t43", app="sh", labels={"dotfiles.watcher": SLUG})
        # A previous pass left a done marker and a verify result: both describe the pre-fix head.
        (self.state / "done").mkdir()
        (self.state / "done" / f"{SLUG}.json").write_text('{"slug": "fix"}', encoding="utf-8")
        (self.state / "verify").mkdir()
        (self.state / "verify" / f"{SLUG}.json").write_text('{"ok": false}', encoding="utf-8")

        result = self.fix_round()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"fix round 1/4 for {SLUG}: sent to the worker (impl)")

        # One message, to the worker's Pi terminal, never to the watcher.
        self.assertEqual(len(self.sends()), 1, self.sends())
        self.assertEqual([call[1] for call in self.calls("send")], ["t42"], self.calls("send"))
        send = self.sends()[0]
        self.assertEqual(send["address"], "t42")
        self.assertTrue(send["text"].startswith("Fix round 1/4 from the lead."), send["text"])
        self.assertIn(FINDINGS.strip().splitlines()[0], send["text"])
        self.assertIn("(true)", send["text"])  # the brief's check, not the fallback wording
        self.assertIn('report.sh done "<one line>"', send["text"])

        # The message and the findings land in the reviews dir, the findings verbatim.
        # tell.sh sends `$(<file)`, which drops trailing newlines.
        message_file = self.review_file("fix-1.md").read_text(encoding="utf-8")
        self.assertEqual(message_file.rstrip("\n"), send["text"])
        self.assertEqual(self.review_file("findings-1.md").read_text(encoding="utf-8"), FINDINGS)

        data = self.state_data()
        self.assertEqual(data["fix"]["round"], 1)
        self.assertFalse(data["fix"]["parked"])
        [entry] = data["fix"]["history"]
        self.assertEqual(entry["round"], 1)
        self.assertEqual(entry["role"], "impl")
        self.assertEqual(entry["fromHead"], self.base_sha)
        self.assertEqual(entry["findings"], str(self.review_file("findings-1.md")))
        self.assertIsInstance(entry["at"], int)

        # The next report.sh done re-runs verify, and review-pack diffs from fromHead.
        self.assertFalse((self.state / "done" / f"{SLUG}.json").exists())
        self.assertFalse((self.state / "verify" / f"{SLUG}.json").exists())

        [event] = self.inbox()
        self.assertEqual(event["kind"], "progress")
        self.assertEqual(event["summary"], "fix round 1/4 (impl)")
        self.assertEqual(event["source"], "watcher")

    def test_round_two_sends_again_from_the_same_head(self) -> None:
        self.assertEqual(self.fix_round().returncode, 0)
        result = self.fix_round()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"fix round 2/4 for {SLUG}: sent to the worker (impl)")
        self.assertEqual(len(self.sends()), 2)
        history = self.state_data()["fix"]["history"]
        self.assertEqual([entry["round"] for entry in history], [1, 2])
        self.assertEqual([entry["fromHead"] for entry in history], [self.base_sha, self.base_sha])
        self.assertEqual(self.spawns(), [])


class EscalationTests(FixTestCase):
    def test_round_three_respawns_on_impl_sonnet_without_telling(self) -> None:
        self.write_state(role="impl", fix={"round": 2, "parked": False, "history": []})
        result = self.fix_round()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(),
            f"fix round 3/4 for {SLUG}: respawned on impl-sonnet (claude-bridge/claude-sonnet-5-5:high)",
        )
        [call] = self.spawns()
        self.assertEqual(call[0], "--respawn")
        self.assertIn("--role", call)
        self.assertEqual(call[call.index("--role") + 1], "impl-sonnet")
        self.assertEqual(call[call.index("--slug") + 1], SLUG)
        message = Path(call[call.index("--brief") + 1])
        self.assertEqual(message, self.review_file("fix-3.md"))
        self.assertEqual(self.sends(), [], "round 3 must not message the exhausted worker")

        text = message.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(PINNED_BRIEF), "the pinned brief comes first, verbatim")
        self.assertIn("## Fix round 3/4 (respawned on impl-sonnet)", text)
        self.assertIn(f"git log --oneline {self.base_sha}..HEAD", text)
        self.assertIn(FINDINGS.strip().splitlines()[0], text)

        data = self.state_data()
        self.assertEqual(data["fix"]["round"], 3)
        self.assertEqual(data["fix"]["history"][-1]["role"], "impl-sonnet")
        self.assertEqual(data["fix"]["history"][-1]["fromHead"], self.base_sha)

    def test_round_four_respawns_on_complex(self) -> None:
        self.write_state(fix={"round": 3, "parked": False, "history": []})
        result = self.fix_round()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("respawned on complex (claude-bridge/claude-opus-5-5:high)", result.stdout)
        [call] = self.spawns()
        self.assertEqual(call[call.index("--role") + 1], "complex")
        self.assertEqual(self.state_data()["fix"]["round"], 4)
        self.assertEqual(self.sends(), [])

    def test_round_four_brief_is_the_base_brief_plus_round_four_only(self) -> None:
        # spawn.sh keeps the pristine brief as <slug>.base.md: round 4 must not stack on round 3.
        (self.state / "briefs" / f"{SLUG}.base.md").write_text(PINNED_BRIEF, encoding="utf-8")
        self.pinned.write_text(
            PINNED_BRIEF + "\n\n## Fix round 3/4 (respawned on impl-sonnet)\nround three findings\n",
            encoding="utf-8",
        )
        round_four_findings = self.root / "findings-4.md"
        round_four_findings.write_text("- P1 src/parser.py:77 round four only\n", encoding="utf-8")
        self.write_state(fix={"round": 3, "parked": False, "history": []})

        result = self.fix(SLUG, str(round_four_findings))

        self.assertEqual(result.returncode, 0, result.stderr)
        text = self.review_file("fix-4.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith(PINNED_BRIEF), "the pristine pinned brief comes first")
        self.assertIn("## Fix round 4/4 (respawned on complex)", text)
        self.assertIn("- P1 src/parser.py:77 round four only", text)
        self.assertNotIn("## Fix round 3/4", text)
        self.assertNotIn("round three findings", text)

    def test_the_respawn_state_merge_survives_the_recorded_round(self) -> None:
        # The real spawn.sh merges terminal/role/model/brief/header into the same state file
        # before it returns; recording the round from the copy read earlier used to undo it.
        self.write_state(fix={"round": 2, "parked": False, "history": []})
        result = self.fix_round(env=self.use_spawner("merging-spawn", FAKE_SPAWN_STATE))
        self.assertEqual(result.returncode, 0, result.stderr)
        data = self.state_data()
        self.assertEqual(data["terminal"], "t77")
        self.assertEqual(data["role"], "impl-sonnet")
        self.assertEqual(data["model"], "fake/merged:high")
        self.assertEqual(data["spawnedAt"], "2025-02-02T00:00:00Z")
        self.assertEqual(data["respawnedAt"], "2025-02-02T00:00:00Z")
        self.assertEqual(data["brief"], str(self.state / "briefs" / f"{SLUG}.md"))
        self.assertEqual(data["header"], {"slug": SLUG, "base": self.base_sha})
        self.assertEqual(data["baseSha"], self.base_sha, "the merge keeps the pinned base")
        self.assertEqual(data["fix"]["round"], 3)
        self.assertEqual(data["fix"]["history"][-1]["role"], "impl-sonnet")

    def test_a_respawn_that_started_the_new_pi_and_then_failed_still_records_the_round(self) -> None:
        # spawn.sh merges the new terminal before prompting: a failed prompt means the round was
        # sent and the new Pi needs inspecting, not a silent retry on top of it.
        self.write_state(fix={"round": 2, "parked": False, "history": []})
        result = self.fix_round(env=self.use_spawner("half-spawn", FAKE_SPAWN_STATE, FAKE_SPAWN_RC="1"))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("respawned on impl-sonnet but spawn.sh reported a problem", result.stderr)
        self.assertIn("inspect hc read t77 before retrying", result.stderr)
        data = self.state_data()
        self.assertEqual(data["terminal"], "t77")
        self.assertEqual(data["fix"]["round"], 3)
        self.assertEqual(data["fix"]["history"][-1]["fromHead"], self.base_sha)

    def test_a_respawn_that_started_nothing_records_no_round(self) -> None:
        self.write_state(fix={"round": 2, "parked": False, "history": []})
        result = self.fix_round(env=dict(self.env, FAKE_SPAWN_FAIL="1"))
        message = self.assert_one_error(result, 1)
        self.assertTrue(message.startswith("refuse: "), message)
        self.assertIn("--respawn needs the existing worktree", message)
        self.assertEqual(self.state_data()["fix"]["round"], 2, "a refused respawn never records a round")
        self.assertEqual(self.state_data()["fix"]["history"], [])
        self.assertFalse(self.review_file("findings-3.md").exists())


class ParkTests(FixTestCase):
    def test_round_five_parks_the_worker_and_wakes_the_lead(self) -> None:
        self.write_state(fix={"round": 4, "parked": False, "history": []})
        result = self.fix_round()
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(result.stdout.strip(), f"parked {SLUG} after 4 fix rounds; ledger need added")
        self.assertEqual(self.sends(), [])
        self.assertEqual(self.spawns(), [])
        data = self.state_data()
        self.assertTrue(data["fix"]["parked"])
        self.assertEqual(data["fix"]["round"], 4, "a parked worker keeps its fourth round")
        [event] = self.inbox()
        self.assertEqual(event["kind"], "failed")
        self.assertIn("fix: parked after 4 rounds; revert or re-scope", event["summary"])

    def test_a_parked_worker_is_refused_before_any_send(self) -> None:
        self.write_state(fix={"round": 4, "parked": True, "history": []})
        message = self.assert_one_error(self.fix_round(), 3)
        self.assertTrue(message.startswith("error: "), message)
        self.assertIn(f"{SLUG} is parked after 4 fix rounds; see the ledger", message)
        self.assertEqual(self.sends(), [])
        self.assertFalse(self.review_file("fix-5.md").exists())


class GuardTests(FixTestCase):
    def test_tell_failure_exits_one_and_does_not_advance_the_round(self) -> None:
        self.worker_terminal(app="sh")  # the incident: the recorded terminal is not a Pi chat
        message = self.assert_one_error(self.fix_round(), 1)
        self.assertTrue(message.startswith("refuse: "), message)
        self.assertIn("not a Pi chat (app=sh)", message)
        self.assertNotIn("fix", self.state_data(), "a refused send never records a round")
        self.assertFalse(self.review_file("findings-1.md").exists())

    def test_missing_findings_file_is_one_line(self) -> None:
        missing = self.root / "no-findings.md"
        message = self.assert_one_error(self.fix(SLUG, str(missing)), 2)
        self.assertTrue(message.startswith("error: "), message)
        self.assertIn("does not exist", message)
        self.assertEqual(self.sends(), [])

    def test_empty_findings_file_is_one_line(self) -> None:
        empty = self.root / "empty.md"
        empty.write_text("  \n", encoding="utf-8")
        message = self.assert_one_error(self.fix(SLUG, str(empty)), 2)
        self.assertIn("is empty", message)
        self.assertEqual(self.sends(), [])

    def test_unknown_slug_is_one_line(self) -> None:
        message = self.assert_one_error(self.fix("gone", str(self.findings)), 2)
        self.assertIn("no worker state for gone", message)

    def test_dry_run_prints_the_round_and_changes_nothing(self) -> None:
        self.write_state(fix={"round": 1, "parked": False, "history": []})
        before = self.state_file().read_text(encoding="utf-8")
        result = self.fix_round("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.splitlines(),
            [f"dry-run: fix round 2/4 for {SLUG}, role impl (opencode-go/deepseek-v4.1-flash:medium)",
             f"dry-run: target: {SCRIPTS / 'tell.sh'} {SLUG} --file {self.review_file('fix-2.md')}",
             f"dry-run: findings: {len(FINDINGS)} bytes would go to {self.review_file('fix-2.md')}"],
        )
        self.assertEqual(self.state_file().read_text(encoding="utf-8"), before)
        self.assertEqual(self.sends(), [])
        self.assertEqual(self.spawns(), [])
        self.assertEqual(self.inbox(), [])
        self.assertFalse(self.reviews.exists(), "a dry run writes no review file")

    def test_dry_run_names_the_respawn_it_would_start(self) -> None:
        self.write_state(fix={"round": 2, "parked": False, "history": []})
        result = self.fix_round("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("role impl-sonnet", result.stdout)
        self.assertIn(f"--respawn --slug {SLUG} --brief {self.review_file('fix-3.md')} --role impl-sonnet",
                      result.stdout)
        self.assertEqual(self.spawns(), [])
        self.assertEqual(self.state_data()["fix"]["round"], 2)


class SpawnRespawnTests(FixTestCase):
    """The real spawn.sh --respawn: same worktree and branch, new model, merged state."""

    def respawn_env(self) -> dict[str, str]:
        env = dict(self.env)
        env.pop("LEAD_SPAWN_SH", None)
        return env

    def respawn_brief(self) -> Path:
        path = self.reviews / SLUG / "fix-3.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(PINNED_BRIEF + "\n\n## Fix round 3/4 (respawned on impl-sonnet)\n" + FINDINGS,
                        encoding="utf-8")
        return path

    def test_respawn_dry_run_keeps_the_pinned_base_and_creates_nothing(self) -> None:
        before = self.state_file().read_text(encoding="utf-8")
        result = self.spawn("--respawn", "--dry-run", "--slug", SLUG,
                            "--brief", str(self.respawn_brief()), "--role", "impl-sonnet",
                            env=self.respawn_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertIn("role=impl-sonnet", lines)
        self.assertIn(f"base_sha={self.base_sha}", lines)
        self.assertNotIn(f"base_sha={self.master_sha}", lines, "the base is never re-resolved")
        self.assertIn(f"path={self.worktree}", lines)
        self.assertIn(f"branch=worktree/{SLUG}", lines)
        self.assertTrue(any(line.startswith("respawn=1") for line in lines), lines)
        self.assertEqual(self.state_file().read_text(encoding="utf-8"), before)
        self.assertEqual(self.calls("run"), [])
        self.assertEqual(self.calls("kill"), [])
        self.assertFalse((self.state / "briefs" / f"{SLUG}.md").read_text(encoding="utf-8")
                         != PINNED_BRIEF, "the pinned brief must not be rewritten by a dry run")

    def test_respawn_replaces_the_terminal_and_merges_the_state(self) -> None:
        self.terminal("lead", "t1", labels={}, cwd=self.repo)
        self.write_state(
            terminal="t42",
            role="impl",
            model="opencode-go/deepseek-v4.1-flash:medium",
            adoptedFrom=["t9"],
            plan={"project": "dotfiles", "name": "quality"},
            fix={"round": 2, "parked": False, "history": [{"round": 1, "role": "impl",
                                                          "at": 1, "findings": "f", "fromHead": self.base_sha}]},
        )
        result = self.spawn("--respawn", "--slug", SLUG, "--brief", str(self.respawn_brief()),
                            "--role", "impl-sonnet", env=self.respawn_env())
        self.assertEqual(result.returncode, 0, result.stderr)

        # The old worker is gone: killed, then removed, after the ownership check.
        self.assertEqual([call[1] for call in self.calls("kill")], ["t42"], self.calls("kill"))
        self.assertEqual([call[1] for call in self.calls("rm")], ["t42"], self.calls("rm"))

        # The new Pi runs in the same worktree and gets the pinned brief.
        [run] = [call for call in self.calls("run") if "--name" in call and SLUG in call]
        self.assertEqual(run[run.index("--name") + 1], SLUG)
        self.assertEqual(run[run.index("--cwd") + 1], str(self.worktree))
        self.assertIn("dotfiles.worker=fix", run)
        self.assertTrue(any("claude-sonnet-5-5" in arg for arg in run), run)
        [send] = self.sends()
        self.assertEqual(send["address"], "t50", "the brief goes to the new terminal")
        self.assertIn("## Fix round 3/4 (respawned on impl-sonnet)", send["text"])
        self.assertIn(f"base: {self.base_sha}", send["text"])

        data = self.state_data()
        self.assertEqual(data["terminal"], "t50")
        self.assertEqual(data["role"], "impl-sonnet")
        self.assertEqual(data["model"], "claude-bridge/claude-sonnet-5-5:high")
        self.assertEqual(data["baseSha"], self.base_sha, "the pinned base survives")
        self.assertEqual(data["fix"]["round"], 2, "the fix loop history survives")
        self.assertEqual(data["adoptedFrom"], ["t9"])
        self.assertEqual(data["plan"], {"project": "dotfiles", "name": "quality"})
        self.assertEqual(data["lead"], {"terminal": "t1", "cwd": str(self.repo)})
        self.assertEqual(data["group"], "quality")
        self.assertIn("respawnedAt", data)
        self.assertEqual(Path(data["brief"]), self.state / "briefs" / f"{SLUG}.md")
        self.assertEqual(
            (self.state / "briefs" / f"{SLUG}.md").read_text(encoding="utf-8").splitlines()[2],
            f"base: {self.base_sha}",
        )
        # The pristine brief is kept: a later round is base + its own findings, never round on round.
        self.assertEqual((self.state / "briefs" / f"{SLUG}.base.md").read_text(encoding="utf-8"),
                         PINNED_BRIEF)

    def test_respawn_stops_the_watcher_before_killing_the_old_pi(self) -> None:
        self.terminal("lead", "t1", labels={}, cwd=self.repo)
        self.terminal("lw-fix", "t43", app="sh", labels={"dotfiles.watcher": SLUG})
        result = self.spawn("--respawn", "--slug", SLUG, "--brief", str(self.respawn_brief()),
                            "--role", "impl-sonnet", env=self.respawn_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        order = self.calls()
        self.assertIn(["kill", "t43"], order)
        self.assertIn(["kill", "t42"], order)
        self.assertLess(order.index(["kill", "t43"]), order.index(["kill", "t42"]),
                        "the watcher must stop before its worker, like close.sh")

    def test_respawn_refuses_when_hc_ls_fails_and_starts_nothing(self) -> None:
        # A failing inventory is not "no old terminal": a second Pi in the worktree is worse.
        before = self.state_file().read_text(encoding="utf-8")
        pinned_before = self.pinned.read_bytes()
        result = self.spawn("--respawn", "--slug", SLUG, "--brief", str(self.respawn_brief()),
                            "--role", "impl-sonnet",
                            env=dict(self.respawn_env(), FAKE_HC_LS_FAIL="1"))
        message = self.assert_one_error(result, 1)
        self.assertTrue(message.startswith("refuse: "), message)
        self.assertIn(f"could not resolve the old terminal for {SLUG}", message)
        self.assertEqual(self.calls("run"), [])
        self.assertEqual(self.calls("kill"), [])
        self.assertEqual(self.calls("rm"), [])
        self.assertEqual(self.sends(), [])
        self.assertEqual(self.state_file().read_text(encoding="utf-8"), before)
        self.assertEqual(self.pinned.read_bytes(), pinned_before)

    def test_respawn_refuses_when_hc_get_fails_for_the_old_terminal(self) -> None:
        # Only exit 3 means "that terminal is gone"; any other hc failure may leave a live Pi.
        result = self.spawn("--respawn", "--slug", SLUG, "--brief", str(self.respawn_brief()),
                            "--role", "impl-sonnet",
                            env=dict(self.respawn_env(), FAKE_HC_GET_FAIL="1"))
        message = self.assert_one_error(result, 1)
        self.assertTrue(message.startswith("refuse: "), message)
        self.assertIn("hc get t42 failed (exit 1)", message)
        self.assertEqual(self.calls("kill"), [])
        self.assertEqual(self.calls("rm"), [])
        self.assertEqual(self.calls("run"), [])

    def test_respawn_refuses_when_two_live_terminals_carry_the_slug(self) -> None:
        twin = {"address": "t44", "name": SLUG, "cwd": str(self.worktree),
                "labels": {"dotfiles.worker": SLUG}, "state": "live",
                "status": {"app": "pi", "state": "idle"}}
        (self.terms / "second.json").write_text(json.dumps(twin), encoding="utf-8")
        result = self.spawn("--respawn", "--slug", SLUG, "--brief", str(self.respawn_brief()),
                            "--role", "impl-sonnet", env=self.respawn_env())
        message = self.assert_one_error(result, 1)
        self.assertTrue(message.startswith("refuse: "), message)
        self.assertIn(f"could not resolve the old terminal for {SLUG}", message)
        self.assertEqual(self.calls("run"), [])
        self.assertEqual(self.calls("kill"), [])
        self.assertEqual(self.sends(), [])

    def test_a_refused_respawn_leaves_the_workers_brief_byte_identical(self) -> None:
        self.terminal("lead", "t1", labels={}, cwd=self.repo)
        self.worker_terminal(labels={"dotfiles.worker": "someone-else"})
        before = self.pinned.read_bytes()
        result = self.spawn("--respawn", "--slug", SLUG, "--brief", str(self.respawn_brief()),
                            "--role", "impl-sonnet", env=self.respawn_env())
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.pinned.read_bytes(), before)
        self.assertEqual(sorted(path.name for path in self.pinned.parent.iterdir()),
                         [f"{SLUG}.base.md", f"{SLUG}.md"],
                         "no staged brief is left behind")

    def test_respawn_refuses_a_terminal_it_does_not_own_before_killing_it(self) -> None:
        self.terminal("lead", "t1", labels={}, cwd=self.repo)
        self.worker_terminal(labels={"dotfiles.worker": "someone-else"})
        before = self.state_file().read_text(encoding="utf-8")
        result = self.spawn("--respawn", "--slug", SLUG, "--brief", str(self.respawn_brief()),
                            "--role", "impl-sonnet", env=self.respawn_env())
        self.assertNotEqual(result.returncode, 0)
        lines = [line for line in result.stderr.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, result.stderr)
        self.assertTrue(lines[0].startswith("refuse: "), lines[0])
        self.assertEqual(self.calls("kill"), [])
        self.assertEqual(self.calls("rm"), [])
        self.assertEqual(self.calls("run"), [])
        self.assertEqual(self.sends(), [])
        self.assertEqual(self.state_file().read_text(encoding="utf-8"), before)

    def test_respawn_needs_an_existing_worker_and_branch(self) -> None:
        self.state_file().unlink()
        message = " ".join(self.spawn("--respawn", "--slug", SLUG, "--brief", str(self.respawn_brief()),
                                     "--role", "impl-sonnet", env=self.respawn_env()).stderr.split())
        self.assertIn("no worker state for fix", message)
        self.assertIn("--respawn continues an existing worker", message)


if __name__ == "__main__":
    unittest.main()
