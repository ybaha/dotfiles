#!/usr/bin/env python3
"""Persistent per-project decision ledger for Pi lead sessions (stdlib only)."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import statepath  # noqa: E402

KINDS = frozenset({"need", "only-you", "decided", "running", "parked"})
STATUSES = frozenset({"open", "done", "undone", "answered"})
TEXT_MAX = 300

USAGE = """usage: ledger.py [-h] [--project P] <command> ...

Commands:
  add KIND "text" [--rec ..] [--unblocks ..] [--revive ..] [--ref SLUG]
  resolve-ref REF [--kind K]   (mark open items with this ref done)
  answer ID [TEXT]
  answer-all-defaults
  park ID --revive ".."
  undo ID
  done ID
  reopen ID
  ls [--kind K] [--open] [--json]
  render
  project                      (print the resolved project name)
  reply "<founder text>"
"""


def eprint(msg: str) -> None:
    print(msg, file=sys.stderr)


def die(msg: str, code: int = 1) -> None:
    eprint(msg)
    raise SystemExit(code)


def ledger_dir() -> Path:
    raw = os.environ.get("LEDGER_DIR")
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".pi/agent/state/ledger"


def sanitize_project(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
    if not s or s in (".", ".."):
        die("invalid project name")
    return s


def git_repo_basename(cwd: Path | None = None) -> str:
    cwd = cwd or Path.cwd()
    try:
        common = subprocess.check_output(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=cwd,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        if common.endswith("/.git"):
            main_root = Path(common).parent
        else:
            main_root = Path(
                subprocess.check_output(
                    ["git", "rev-parse", "--show-toplevel"],
                    cwd=cwd,
                    stderr=subprocess.DEVNULL,
                    text=True,
                ).strip()
            )
        return main_root.name
    except (subprocess.CalledProcessError, FileNotFoundError):
        return cwd.name


def normalize_text(field: str, value: str, required: bool = False) -> str:
    value = re.sub(r"[\s\x00-\x1f\x7f]+", " ", value).strip()
    if required and not value:
        die(f"{field} required and non-empty")
    if len(value) > TEXT_MAX:
        die(f"{field} exceeds {TEXT_MAX} characters")
    return value


def optional_text(value: str | None) -> str:
    if value is None:
        return ""
    return normalize_text("field", value, required=False)


def now() -> int:
    return int(time.time())


def empty_doc(project: str) -> dict[str, Any]:
    t = now()
    return {
        "project": project,
        "next_id": 1,
        "updated_at": t,
        "items": [],
    }


def load_doc(path: Path, project: str) -> dict[str, Any]:
    if not path.is_file():
        return empty_doc(project)
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError, ValueError):
        die(f"ledger unreadable: {path}")
    if "next_id" not in data:
        data["next_id"] = max((it.get("id", 0) for it in data.get("items", [])), default=0) + 1
    return data


def save_doc(path: Path, doc: dict[str, Any]) -> None:
    statepath.guard_write(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    doc["updated_at"] = now()
    payload = json.dumps(doc, separators=(",", ":")) + "\n"
    tmp = path.with_name(path.name + ".tmp" + str(os.getpid()))
    with tmp.open("w", encoding="utf-8") as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def lock_path(ledger: Path, project: str) -> Path:
    return ledger / f".{project}.lock"


def with_lock(ledger: Path, project: str, exclusive: bool, fn):
    statepath.guard_write(ledger)
    ledger.mkdir(mode=0o700, parents=True, exist_ok=True)
    lp = lock_path(ledger, project)
    with lp.open("a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        try:
            return fn()
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def mutate(ledger: Path, project: str, fn) -> Any:
    path = ledger / f"{project}.json"

    def inner():
        doc = load_doc(path, project)
        result = fn(doc)
        save_doc(path, doc)
        return result

    return with_lock(ledger, project, True, inner)


def read_doc(ledger: Path, project: str) -> dict[str, Any]:
    path = ledger / f"{project}.json"

    def inner():
        return load_doc(path, project)

    return with_lock(ledger, project, False, inner)


def find_item(doc: dict[str, Any], item_id: int) -> dict[str, Any] | None:
    for it in doc["items"]:
        if it["id"] == item_id:
            return it
    return None


def new_item(
    doc: dict[str, Any],
    kind: str,
    text: str,
    rec: str = "",
    unblocks: str = "",
    revive: str = "",
    ref: str = "",
) -> int:
    iid = doc["next_id"]
    doc["next_id"] = iid + 1
    t = now()
    item: dict[str, Any] = {
        "id": iid,
        "kind": kind,
        "text": text,
        "rec": rec,
        "unblocks": unblocks,
        "revive": revive,
        "asked_at": t,
        "status": "open",
        "answer": "",
        "updated_at": t,
    }
    if ref:
        item["ref"] = ref
    doc["items"].append(item)
    return iid


def cmd_add(ledger: Path, project: str, args: argparse.Namespace) -> None:
    if args.kind not in KINDS:
        die(f"invalid kind: {args.kind}")
    text = normalize_text("text", args.text, required=True)
    rec = optional_text(args.rec)
    unblocks = optional_text(args.unblocks)
    revive = optional_text(args.revive)
    ref = optional_text(args.ref)

    def do(doc):
        return new_item(doc, args.kind, text, rec, unblocks, revive, ref)

    iid = mutate(ledger, project, do)
    print(iid)


def cmd_answer(ledger: Path, project: str, args: argparse.Namespace) -> None:
    def do(doc):
        it = find_item(doc, args.id)
        if not it:
            die(f"no item #{args.id}")
        if it["kind"] != "need":
            die(f"#{args.id} is not a need item")
        if it["status"] != "open":
            die(f"#{args.id} is not open")
        if args.text is not None:
            ans = normalize_text("answer", args.text, required=True)
        elif it.get("rec"):
            ans = it["rec"]
        else:
            die(f"#{args.id} has no recommendation and no answer text")
        it["status"] = "answered"
        it["answer"] = ans
        it["updated_at"] = now()
        return ans

    ans = mutate(ledger, project, do)
    print(f"#{args.id} answered: {ans}")


def apply_need_rec(doc: dict[str, Any], item_id: int) -> str:
    it = find_item(doc, item_id)
    if not it or it["kind"] != "need" or it["status"] != "open":
        return f"#{item_id} not an open need, skipped"
    if not it.get("rec"):
        return f"#{item_id} no recommendation, left open"
    it["status"] = "answered"
    it["answer"] = it["rec"]
    it["updated_at"] = now()
    return f"#{item_id} answered: {it['rec']}"


def cmd_answer_all_defaults(ledger: Path, project: str) -> None:
    lines: list[str] = []

    def do(doc):
        for it in doc["items"]:
            if it["kind"] == "need" and it["status"] == "open":
                lines.append(apply_need_rec(doc, it["id"]))
        return None

    mutate(ledger, project, do)
    for line in lines:
        print(line)


def cmd_park(ledger: Path, project: str, args: argparse.Namespace) -> None:
    revive = normalize_text("revive", args.revive, required=True)

    def do(doc):
        it = find_item(doc, args.id)
        if not it:
            die(f"no item #{args.id}")
        if it["status"] != "open":
            die(f"#{args.id} is not open")
        if it["kind"] != "parked":
            it["was"] = it["kind"]
        it["kind"] = "parked"
        it["revive"] = revive
        it["status"] = "open"
        it["updated_at"] = now()

    mutate(ledger, project, do)


def cmd_undo(ledger: Path, project: str, args: argparse.Namespace) -> None:
    def do(doc):
        it = find_item(doc, args.id)
        if not it:
            die(f"no item #{args.id}")
        if it["kind"] != "decided":
            die(f"#{args.id} is not a decided item")
        it["status"] = "undone"
        it["updated_at"] = now()

    mutate(ledger, project, do)


def cmd_done(ledger: Path, project: str, args: argparse.Namespace) -> None:
    def do(doc):
        it = find_item(doc, args.id)
        if not it:
            die(f"no item #{args.id}")
        it["status"] = "done"
        it["updated_at"] = now()

    mutate(ledger, project, do)


def cmd_resolve_ref(ledger: Path, project: str, args: argparse.Namespace) -> None:
    ref = normalize_text("ref", args.ref, required=True)
    if args.kind and args.kind not in KINDS:
        die(f"invalid kind: {args.kind}")
    resolved: list[int] = []

    def do(doc):
        for it in doc["items"]:
            if it.get("ref") != ref or it["status"] != "open":
                continue
            if args.kind and it["kind"] != args.kind:
                continue
            it["status"] = "done"
            it["updated_at"] = now()
            resolved.append(it["id"])
        return None

    mutate(ledger, project, do)
    print(" ".join(f"#{i}" for i in resolved) if resolved else "nothing open")


def cmd_reopen(ledger: Path, project: str, args: argparse.Namespace) -> None:
    def do(doc):
        it = find_item(doc, args.id)
        if not it:
            die(f"no item #{args.id}")
        it["status"] = "open"
        if it["kind"] == "need":
            it["answer"] = ""
        it["updated_at"] = now()

    mutate(ledger, project, do)


def cmd_ls(ledger: Path, project: str, args: argparse.Namespace) -> None:
    doc = read_doc(ledger, project)
    items = sorted(doc["items"], key=lambda x: x["id"])
    if args.kind:
        if args.kind not in KINDS:
            die(f"invalid kind: {args.kind}")
        items = [it for it in items if it["kind"] == args.kind]
    if args.open:
        items = [it for it in items if it["status"] == "open"]
    if args.json:
        print(json.dumps(items))
        return
    for it in items:
        parts = [f"#{it['id']}", it["kind"], f"[{it['status']}]", it["text"]]
        if it.get("rec"):
            parts.append(f"(rec: {it['rec']})")
        print(" ".join(parts))


def render_item_line(it: dict[str, Any]) -> str:
    line = f"- #{it['id']} {it['text']}"
    if it.get("rec"):
        line += f" _(rec: {it['rec']})_"
    if it.get("unblocks"):
        line += f" — unblocks: {it['unblocks']}"
    if it.get("revive"):
        line += f" — revive: {it['revive']}"
    return line


def cmd_render(ledger: Path, project: str) -> None:
    doc = read_doc(ledger, project)
    items = doc["items"]
    print(f"# Ledger: {project}")

    needs_you = [
        it
        for it in items
        if it["status"] == "open" and it["kind"] in ("need", "only-you")
    ]
    if needs_you:
        print("\n## Needs you")
        for it in sorted(needs_you, key=lambda x: x["id"]):
            print(render_item_line(it))

    running = [it for it in items if it["status"] == "open" and it["kind"] == "running"]
    if running:
        print("\n## Running")
        for it in sorted(running, key=lambda x: x["id"]):
            print(render_item_line(it))

    parked = [it for it in items if it["kind"] == "parked" and it["status"] == "open"]
    if parked:
        print("\n## Parked")
        for it in sorted(parked, key=lambda x: x["id"]):
            print(render_item_line(it))

    decided = [
        it
        for it in items
        if it["kind"] == "decided" and it["status"] == "open"
    ]
    if decided:
        print("\n## Decided for you")
        for it in sorted(decided, key=lambda x: x["id"]):
            print(render_item_line(it) + f" (`undo #{it['id']}`)")

    compact = [it for it in items if it["status"] in ("done", "answered")]
    if compact:
        print("\n## Done / answered")
        for it in sorted(compact, key=lambda x: x["id"]):
            extra = ""
            if it.get("answer"):
                extra = f" → {it['answer']}"
            print(f"- #{it['id']} [{it['kind']}/{it['status']}] {it['text']}{extra}")


def parse_ids(tokens: list[str]) -> list[int] | None:
    ids: list[int] = []
    for tok in tokens:
        tok = tok.lstrip("#").strip()
        if not tok:
            continue
        if not (tok.isascii() and tok.isdigit()):
            return None
        ids.append(int(tok))
    return ids


def is_defaults_clause(clause: str) -> bool:
    c = clause.strip().lower()
    return c in (
        "defaults for the rest",
        "rest",
        "all",
        "defaults",
        "all defaults",
    )


def process_reply_clause(doc: dict[str, Any], clause: str, touched_needs: set[int]) -> tuple[list[str], list[str], bool]:
    """Returns (output_lines, unknown_clauses, is_unknown_whole_clause)."""
    raw = clause.strip()
    if not raw:
        return [], [], False
    low = raw.lower()

    if is_defaults_clause(raw):
        lines = []
        for it in doc["items"]:
            if it["kind"] == "need" and it["status"] == "open" and it["id"] not in touched_needs:
                lines.append(apply_need_rec(doc, it["id"]))
                touched_needs.add(it["id"])
        return lines, [], False

    m = re.match(r"^(ok|yes|agree)\s+(.+)$", raw, re.IGNORECASE | re.DOTALL)
    if m:
        rest = m.group(2).strip()
        id_tokens = re.findall(r"#?\d+", rest)
        ids = parse_ids(id_tokens)
        if ids is None or (not ids and rest):
            return [], [raw], True
        lines = []
        for iid in ids:
            it = find_item(doc, iid)
            if not it or it["kind"] != "need" or it["status"] != "open":
                lines.append(f"#{iid} not an open need, skipped")
                continue
            touched_needs.add(iid)
            lines.append(apply_need_rec(doc, iid))
        return lines, [], False

    m = re.match(r"^park\s+(.+)$", raw, re.IGNORECASE)
    if m:
        rest = m.group(1).strip()
        id_tokens = re.findall(r"#?\d+", rest)
        ids = parse_ids(id_tokens)
        if ids is None or not ids:
            return [], [raw], True
        lines = []
        for iid in ids:
            it = find_item(doc, iid)
            if not it or it["status"] != "open":
                lines.append(f"#{iid} not an open need, skipped")
                continue
            if it["kind"] != "parked":
                it["was"] = it["kind"]
            it["kind"] = "parked"
            it["revive"] = "founder parked"
            it["status"] = "open"
            it["updated_at"] = now()
            lines.append(f"#{iid} parked")
        return lines, [], False

    m = re.match(r"^(no|skip)\s+(\d+)$", low)
    if m:
        iid = int(m.group(2))
        it = find_item(doc, iid)
        if not it or it["kind"] != "need" or it["status"] != "open":
            return [f"#{iid} not an open need, skipped"], [], False
        touched_needs.add(iid)
        it["status"] = "answered"
        it["answer"] = "no"
        it["updated_at"] = now()
        return [f"#{iid} answered: no"], [], False

    m = re.match(r"^done\s+(\d+)$", low)
    if m:
        iid = int(m.group(1))
        it = find_item(doc, iid)
        if not it or it["kind"] != "only-you" or it["status"] != "open":
            return [f"#{iid} not an open need, skipped"], [], False
        it["status"] = "done"
        it["updated_at"] = now()
        return [f"#{iid} done"], [], False

    return [], [raw], True


_NEXT_CLAUSE = (
    r"(?:ok|yes|agree|park|no|skip|done|defaults for the rest|all defaults|defaults|rest|all)"
)


def split_reply_clauses(text: str) -> list[str]:
    text = text.strip()
    if not text:
        return []
    chunks: list[str] = []
    sep = re.compile(
        rf",\s*(?![#]?\d)|\s+and\s+(?={_NEXT_CLAUSE}\b)",
        re.IGNORECASE,
    )
    for seg in re.split(r"[;\n]", text):
        seg = seg.strip()
        if not seg:
            continue
        chunks.extend(s.strip() for s in sep.split(seg) if s.strip())
    merged: list[str] = []
    for part in chunks:
        if merged and re.match(r"^#?\d", part):
            merged[-1] = f"{merged[-1]}, {part}"
        else:
            merged.append(part)
    return merged


def cmd_reply(ledger: Path, project: str, args: argparse.Namespace) -> None:
    text = args.text
    clauses = split_reply_clauses(text)

    out_lines: list[str] = []
    unknowns: list[str] = []
    touched_needs: set[int] = set()

    def do(doc):
        nonlocal out_lines, unknowns
        for clause in clauses:
            lines, unk, _ = process_reply_clause(doc, clause, touched_needs)
            out_lines.extend(lines)
            unknowns.extend(unk)
        return None

    mutate(ledger, project, do)
    for line in out_lines:
        print(line)
    for u in unknowns:
        print(f'unknown: "{u}"')
    if unknowns:
        raise SystemExit(3)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ledger.py", add_help=False)
    p.add_argument("-h", "--help", action="store_true")
    p.add_argument("--project", dest="project_opt")
    p.add_argument("remainder", nargs=argparse.REMAINDER)
    return p


def parse_argv(argv: list[str]) -> tuple[str | None, list[str]]:
    """Extract --project from anywhere; return (project, remaining args)."""
    project = None
    rest: list[str] = []
    i = 0
    while i < len(argv):
        if argv[i] in ("-h", "--help"):
            rest.append(argv[i])
            i += 1
        elif argv[i] == "--project" and i + 1 < len(argv):
            project = argv[i + 1]
            i += 2
        elif argv[i].startswith("--project="):
            project = argv[i].split("=", 1)[1]
            i += 1
        else:
            rest.append(argv[i])
            i += 1
    env_project = os.environ.get("LEDGER_PROJECT")
    if project is None and env_project:
        project = env_project
    if project is None:
        project = git_repo_basename()
    return sanitize_project(project), rest


def main(argv: list[str] | None = None) -> None:
    try:
        dispatch(argv)
    except statepath.StateGuardError as err:
        # The test-isolation refusal is one line; other I/O errors keep their usual behaviour.
        die(f"error: {err}")


def dispatch(argv: list[str] | None = None) -> None:
    argv = argv if argv is not None else sys.argv[1:]
    project, rest = parse_argv(argv)
    if not rest or rest[0] in ("-h", "--help") or (len(rest) == 1 and rest[0] == "help"):
        print(USAGE, end="")
        return

    ledger = ledger_dir()
    cmd = rest[0]
    sub = rest[1:]

    if cmd == "project":
        print(project)
        return

    if cmd == "add":
        ap = argparse.ArgumentParser(prog="add")
        ap.add_argument("kind")
        ap.add_argument("text")
        ap.add_argument("--rec")
        ap.add_argument("--unblocks")
        ap.add_argument("--revive")
        ap.add_argument("--ref")
        try:
            args = ap.parse_args(sub)
        except SystemExit:
            die("usage: add KIND \"text\" [--rec ..] [--unblocks ..] [--revive ..] [--ref SLUG]")
        cmd_add(ledger, project, args)
    elif cmd == "resolve-ref":
        ap = argparse.ArgumentParser(prog="resolve-ref")
        ap.add_argument("ref")
        ap.add_argument("--kind")
        try:
            args = ap.parse_args(sub)
        except SystemExit:
            die("usage: resolve-ref REF [--kind K]")
        cmd_resolve_ref(ledger, project, args)
    elif cmd == "answer":
        ap = argparse.ArgumentParser(prog="answer")
        ap.add_argument("id", type=int)
        ap.add_argument("text", nargs="?")
        try:
            args = ap.parse_args(sub)
        except SystemExit:
            die("usage: answer ID [TEXT]")
        cmd_answer(ledger, project, args)
    elif cmd == "answer-all-defaults":
        cmd_answer_all_defaults(ledger, project)
    elif cmd == "park":
        ap = argparse.ArgumentParser(prog="park")
        ap.add_argument("id", type=int)
        ap.add_argument("--revive", required=True)
        try:
            args = ap.parse_args(sub)
        except SystemExit:
            die("usage: park ID --revive \"..\"")
        cmd_park(ledger, project, args)
    elif cmd == "undo":
        ap = argparse.ArgumentParser(prog="undo")
        ap.add_argument("id", type=int)
        try:
            args = ap.parse_args(sub)
        except SystemExit:
            die("usage: undo ID")
        cmd_undo(ledger, project, args)
    elif cmd == "done":
        ap = argparse.ArgumentParser(prog="done")
        ap.add_argument("id", type=int)
        try:
            args = ap.parse_args(sub)
        except SystemExit:
            die("usage: done ID")
        cmd_done(ledger, project, args)
    elif cmd == "reopen":
        ap = argparse.ArgumentParser(prog="reopen")
        ap.add_argument("id", type=int)
        try:
            args = ap.parse_args(sub)
        except SystemExit:
            die("usage: reopen ID")
        cmd_reopen(ledger, project, args)
    elif cmd == "ls":
        ap = argparse.ArgumentParser(prog="ls")
        ap.add_argument("--kind")
        ap.add_argument("--open", action="store_true")
        ap.add_argument("--json", action="store_true")
        args = ap.parse_args(sub)
        cmd_ls(ledger, project, args)
    elif cmd == "render":
        cmd_render(ledger, project)
    elif cmd == "reply":
        ap = argparse.ArgumentParser(prog="reply")
        ap.add_argument("text")
        try:
            args = ap.parse_args(sub)
        except SystemExit:
            die('usage: reply "<founder text>"')
        cmd_reply(ledger, project, args)
    else:
        die(f"unknown command: {cmd}")


if __name__ == "__main__":
    main()
