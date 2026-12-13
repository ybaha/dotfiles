# PLAN: lead quality loop + agent-stack layout

Work order: `~/.pi/agent/state/briefs/lead-quality/WO-lead-quality.md`. Opus plans, integrates and judges; `worker-oc` (DeepSeek) implements each slice; two `reviewer-sonnet` runs (spec, standards) review each slice from one review-package file; findings get an accept/reject line below.

`L` = `files/home/.pi/agent/skills/lead`. `S` = `~/.pi/agent/state`. `W` = watcher state dir (`$WORKTREE_WATCHERS_DIR`, default `S/worktree-watchers`).

## Baseline (master, before any change)

| Suite | Result |
| --- | --- |
| `cd L/tests && python3 -m unittest test_lead_events test_lead_inbox test_lead_quiet` | 48 OK |
| `bash L/tests/test_qa_slot.sh` | OK |
| `bash L/tests/test_spawn_roles.sh` | 1 FAIL ("default role" expects Sonnet; roles.conf says DeepSeek) — pre-existing |
| `python3 -m unittest tests/test_lead_feed.py tests/test_lead_ledger.py tests/test_lead_where.py tests/test_hc_lead.py` | all OK |
| `python3 -m unittest tests/test_hc_watch.py` | 18 failures, 1 error (known) |
| `node --test tests/*.test.mjs` | 64 tests, 62 pass, 1 fail (`pi-cheap-compact`, missing `jiti`; known) |

`mypy` is not installed (not installing it). `shellcheck` is available and used where cheap.

## Target layout

```
L/
  SKILL.md            short: flow + rules; detail lives in README/templates/LEAD.md
  README.md           NEW: one line per script/module/template (the map)
  roles.conf
  scripts/            public commands only, stable paths (briefs, skills, prompts, extensions call these)
    spawn.sh prompt.sh tell.sh status.sh where.sh ledger.sh report.sh report-done.sh close.sh stop.sh
    watch.sh watch-gc.sh feed.sh qa-slot.sh pick-model.sh reap-orphans.sh
    verify.sh review-pack.sh fix.sh plan.sh lessons.sh            (NEW)
    lib.sh            sourced bash helpers (sourced by path from tests and scripts; stays)
    watch.py          stays: watch-gc/close.sh validate a watcher PID by this exact argv path
  lib/                python modules (imported or exec'd by the .sh wrappers)
    events.py ledger.py report.py where.py                         (moved from scripts/, git mv)
    statepath.py brief.py verify.py review.py plan.py fixloop.py   (NEW)
  schemas/            inbox-event.v1.json + NEW brief-header.v1.json, verify-result.v1.json, plan.v1.json
  templates/          worker-brief.md (front matter) work-order.md review-checklist.md STATUS.md
                      + NEW review-spec.md review-standards.md
  tests/              ALL lead tests + bin/ fakes; run.sh = the one entry point (one-shot, timeouts)
```

Decisions:
- `.sh` wrappers are the public API. The moved `.py` files get no shims: no brief, skill, prompt or extension calls them by path (grepped repo + `S/briefs`); running watchers imported `events` at start, new watchers use the new path. `docs/agent-stack/LEAD.md` path mentions are updated.
- Repo-root `tests/test_lead_*.py`, `tests/test_hc_lead.py`, `tests/test_hc_watch.py` move into `L/tests/` (path constants fixed). The node tests (`tests/lead-*.test.mjs`) stay in `tests/`: they test `extensions/lead-inbox.ts` and need `tests/pi-test-runtime.mjs`; `run.sh` runs them when the repo checkout is present and says "skipped" otherwise (the live `~/.pi/agent` copy has no `tests/`).
- `__pycache__` is already gitignored (`**/__pycache__/`) and untracked; delete the on-disk dirs, add `PYTHONDONTWRITEBYTECODE=1` in `run.sh`.
- Left alone on purpose: `docs/agent-stack/work-orders/*` (historical), other skills, `S` layout (only new subdirs listed below), `close-all` scripts, `lib.sh` stays one file (splitting it would break `source` callers).

New state (all overridable by env, all refused under the real `S` when `PI_LEAD_TEST=1`):

| What | Path | Env |
| --- | --- | --- |
| pinned brief per worker | `W/briefs/<slug>.md` | (W) |
| verify result + log + lock | `W/verify/<slug>.json`, `.log`, `.lock` | (W) |
| review packs + verdicts + findings | `S/reviews/<slug>/pack-<n>.md`, `verdict.md`, `findings-<round>.md` | `LEAD_REVIEWS_DIR` |
| plans | `S/plans/<project>/<plan>.json` | `LEAD_PLANS_DIR` |
| lessons | `S/lessons/<project>.md` | `LEAD_LESSONS_DIR` |

Worker state `W/<slug>.json` gains: `baseSha`, `brief` (pinned path), `header` (object or null), `fix` (`{round, history:[{round, role, at, findings, fromHead}], parked}`), and `plan` (`{project, name}` when spawned by plan.sh).

## Slices

Order: S0 → (S8 ‖ S3) → merge master → (S1 ‖ S3b) → S2 → (S4 ‖ S6 ‖ S7b) → S5 → S7a → S9 → S10. Never two subagents on one file: S8 leaves `watch.py` to S3 (Opus adds its two guard lines as glue after both land). `blocked_by` lists hard dependencies. Every acceptance command runs from the worktree root and is wrapped in `timeout`.

### S0 layout — blocked_by: none
Goal: target layout above, one test entry point, README map; behaviour unchanged.
Files: `git mv` `L/scripts/{events,ledger,report,where}.py` → `L/lib/`; update `L/scripts/{ledger,report,where}.sh`, `L/scripts/lib.sh` (events path), `L/scripts/watch.py` (import path), `L/lib/report.py` (import path); `git mv tests/test_lead_{feed,ledger,where}.py tests/test_hc_{lead,watch}.py` → `L/tests/` and fix their path constants; existing `L/tests/*.py` path constants; new `L/tests/run.sh`, `L/README.md`; `docs/agent-stack/LEAD.md` path mentions; `L/SKILL.md` first paragraph (script list) only.
`run.sh`: `set -uo pipefail`; exports `PYTHONDONTWRITEBYTECODE=1`; runs each python test module with `timeout 300 python3 -m unittest`, each `test_*.sh` with `timeout 120 bash`, `bash -n` on every `scripts/*.sh`, and `timeout 300 node --test tests/lead-*.test.mjs` from the repo root when found; `--quick` skips `test_hc_watch.py`; prints one `ok|FAIL|skip <suite>` line each and a summary; exit 1 on any failure; `KNOWN_FAIL` list (test_hc_watch, test_spawn_roles default) reported as `known` not FAIL only when the failure count matches the baseline.
Accept: `timeout 900 bash L/tests/run.sh` → same results as baseline; `git grep -n "skills/lead/scripts/\(events\|ledger\|report\|where\)\.py"` → only historical work orders.

### S8 test isolation guard — blocked_by: S0
Goal: no test can write the real `S`.
Files: new `L/lib/statepath.py` (`real_state_root() -> Path` from `pwd.getpwuid(os.getuid()).pw_dir`, `guard_write(path: Path) -> None` raises `StateGuardError("refuse: test run (PI_LEAD_TEST=1) tried to write the real state dir <path>; set WORKTREE_WATCHERS_DIR/LEDGER_DIR/LEAD_*_DIR to a temp dir")` when `PI_LEAD_TEST=1` and realpath is under the real root); call it in `lib/events.py` `_write_line`, `lib/ledger.py` save path, `lib/report.py` `write_marker` (watch.py: glue by Opus after S3); bash `guard_state_write PATH` in `scripts/lib.sh` used by `write_worker_state`, spawn's setup log dir; TS `assertTestSafe(path)` in `extensions/lead-inbox.ts` `writeJsonAtomic`; `run.sh` exports `PI_LEAD_TEST=1` and temp `HOME`-independent dirs for every env above plus `LEAD_VERIFY_AUTO=0`; new `L/tests/test_state_guard.py` (unit: guard refuses/permits) and a run.sh snapshot step: list path+mtime+size of `S/{ledger,plans,reviews,lessons}/**` and `W/*.json`, `W/inbox/*` before and after all suites; any new/changed path fails with the list (live leads can write meanwhile: message says "re-run if a live lead wrote it").
Accept: `timeout 900 bash L/tests/run.sh` (incl. `ok real-state untouched`); `PI_LEAD_TEST=1 python3 -c` writing an event to the real dir → one-line refusal.

### S1 brief header + pinned base — blocked_by: S8, S3
Goal: machine-readable brief header, validated at spawn; base SHA pinned.
Header (YAML-subset front matter, first line `---`): `slug`, `base` (filled by spawn), `files` (flow list of globs, `**` allowed), `check` (string; may be empty only for `kind: research`), `blocked_by` (flow list of slugs), `group` (string or empty), `role` (roles.conf role), `kind` (`code`|`research`).
Files: new `L/lib/brief.py` (`@dataclass(frozen=True) BriefHeader`; `parse(text) -> tuple[BriefHeader | None, str]` (None = no front matter); `validate(...)` raising `BriefError` with one line naming the fix, e.g. `brief header: files is empty; list the globs the worker may touch`; `pin(text, base_sha) -> str`; `to_dict`; CLI `brief.py check FILE [--slug S] [--roles roles.conf]` prints header JSON, `brief.py pin FILE --base SHA --out PATH`); `L/schemas/brief-header.v1.json`; `L/templates/worker-brief.md` (front matter block at top, plus bug-repro and no-sub-workers lines from §5); `L/scripts/spawn.sh` (validate before any side effect; header `role`/`group` used when flags absent, conflicting flag → error; resolve `BASE_SHA=$(git rev-parse BASE)`; write pinned brief `W/briefs/<slug>.md` and send that file; dry-run prints `base_sha=` and `header=ok|none`); `L/scripts/lib.sh` `write_worker_state` (extra args → `baseSha`, `brief`, `header`); `L/tests/test_brief.py`.
No header → warning `note: brief has no header; verify will only check commits and a clean tree` (keeps old briefs working).
Accept: `cd L/tests && timeout 120 python3 -m unittest test_brief`; `timeout 60 bash L/tests/test_spawn_roles.sh` (dry-run still works, header error case added).

### S3 tell.sh + hidden watchers — blocked_by: S0 (parallel with S8)
Goal: one safe way to message a worker; watchers are not chat-like tabs.
Files: new `L/scripts/tell.sh SLUG (--file F | TEXT…)`: state → `terminal_for_state` (resolves the unique live name = slug; a watcher is `lw-<slug>` so never matches), `hc get`: must be live, `labels["dotfiles.worker"]==slug`, cwd == worktreePath, `status.app == "pi"`; else one line `refuse: <slug> terminal <addr> is <why>; …`. `hc send` (pastes and presses Enter). `L/scripts/prompt.sh` becomes a 2-line exec shim to `tell.sh`. `L/scripts/watch.sh`: watcher labels only `dotfiles.watcher=<slug>` (no herdr/ovis tab labels → no tab). `L/scripts/watch.py`: if stdin is a tty and has input (non-blocking `select`), drain it and emit one watcher `failed` event `message for <slug> went to its watcher lw-<slug>; resend with tell.sh <slug>` (once per 10 min) → the lead is woken and where.sh shows it. Tests: `L/tests/test_tell.py` (fake hc: pi ok, app=sh refused, missing terminal refused, watcher never targeted), watcher-label assertion.
Accept: `cd L/tests && timeout 120 python3 -m unittest test_tell test_hc_lead`.

### S3b shared helpers_active — blocked_by: S3, merge of master 483077e (lead request)
Goal: master's `where.py helpers_active()` (Pi background subagents still writing output = running) becomes the one helper; watch.py's idle heuristic uses it instead of scraping the screen for "N running agents".
Files: new `L/lib/activity.py` (`helpers_active(worktree: str, now: float | None = None) -> bool`, `HELPER_FRESH_SECONDS`), `L/lib/where.py` (import it, drop the copy), `L/scripts/watch.py` (`agents_running(address)` callers use `activity.helpers_active(state worktreePath)`; screen scrape removed), tests: `L/tests/test_activity.py`, keep master's where test.
Accept: `cd L/tests && timeout 300 python3 -m unittest test_activity test_lead_where`; `run.sh` test_hc_watch count not worse than baseline.

### S2 verify — blocked_by: S1
Goal: "done" is only trusted after `verify.sh`.
Files: new `L/lib/verify.py` + `L/scripts/verify.sh SLUG [--timeout SEC] [--bg]`, `L/schemas/verify-result.v1.json`, hook in `L/lib/report.py` (on `done`, unless `LEAD_VERIFY_AUTO=0`: detached `subprocess.Popen([... "timeout", str(t+30), verify.sh, slug, "--bg"], start_new_session=True, stdio→W/verify/<slug>.log)`; returns at once), `L/tests/test_verify.py`.
Rules: base = state `baseSha` or `git merge-base <base> HEAD`; `code`: ahead > 0; dirty = 0 (same exclusions as `count_dirty_excluding_herdr`); every `git diff --name-only base..HEAD` path matches a `files` glob (`**` any depth, `*` no slash); `check` passes via `bash -c` in the worktree under `timeout` (default 900 s, `LEAD_VERIFY_TIMEOUT`), last 60 output lines to `.log`. `research`: ahead must be 0, dirty 0, check optional. No header: ahead > 0 and dirty 0 only, `limited: true`. Per-slug `flock`; `--bg` exits 0 if already running.
Result (`@dataclass VerifyResult`): `v=1, slug, ok, at (unix), head, base, ahead, dirty, kind, limited, outside: [paths], check: {cmd, rc, timed_out, secs} | null, reasons: [one-liners]`. Atomic write to `W/verify/<slug>.json`. `ok` → watcher `progress` event `verify: ok (…)`; not ok → watcher `failed` event `verify: <first reason>` (≤200) so auto-wake fires. Exit 0 ok / 1 failed / 2 usage. Helper `verify.status(root, slug, head) -> "verified"|"failed"|"stale"|"running"|"none"` (stale = result head ≠ current head) used by where/plan.
Accept: `cd L/tests && timeout 300 python3 -m unittest test_verify test_lead_events`.

### S4 review package + reviewer prompts — blocked_by: S2
Files: new `L/lib/review.py`, `L/scripts/review-pack.sh SLUG [--since SHA]`, `L/tests/test_review_pack.py`. (`L/templates/review-spec.md` and `review-standards.md` are written by Opus up front: they are prompt text and are used by hand for every slice review.)
Pack `LEAD_REVIEWS_DIR/<slug>/pack-<n>.md` (n = 1 + highest existing): brief (pinned), base SHA, `--since` (default: state `fix.history[-1].fromHead` if any, else base) → "diff range", `git log --oneline range`, `diff --stat`, `diff -U10` capped at `LEAD_REVIEW_MAX_BYTES` (default 150000) with skipped generated files listed (lockfiles, `*.min.*`, `*.map`, `dist/`, `build/`, `*.snap`, `__pycache__`), then the verify result JSON (or "not verified"). Prints the path.
Accept: `cd L/tests && timeout 120 python3 -m unittest test_review_pack`.

### S6 plans with dependencies — blocked_by: S2 (parallel with S4)
Files: new `L/lib/plan.py`, `L/scripts/plan.sh`, `L/schemas/plan.v1.json`, `L/tests/test_plan.py`.
Plan JSON `@dataclass Plan{v:1, project, name, repo, base, merge_required: bool, tasks: [Task{slug, brief, role, group|null, blocked_by: [slug], status}]}`; status ∈ `pending running done verified merged failed`; validation one-line errors (unknown dep, cycle, duplicate slug, bad slug/role/group). Commands: `plan.sh add PLAN --slug S --brief F [--role R] [--group G] [--blocked-by a,b] [--repo R --base B] [--merge-required]`; `plan.sh ls [PLAN] [--json]`; `plan.sh next PLAN [--dry-run]`; `plan.sh done PLAN SLUG`. `next` holds a flock on the plan, refreshes every status from the world (state file, done marker, `verify.status`, branch merged), then spawns each `pending` task whose deps are `verified` or `merged` (`merged` only when `merge_required`) via `${LEAD_SPAWN_SH:-scripts/spawn.sh} --slug --brief --role [--group G] [--next when another task depends on it] --repo --base`; a task whose worker state or branch exists is never spawned again (idempotent). Prints one line per action and `plan complete` when all are verified/merged. Project = main repo basename (same rule as ledger). `plan.summary(plan) -> {total, verified, running, ready, blocked}` for where/TS.
Accept: `cd L/tests && timeout 120 python3 -m unittest test_plan`.

### S5 fix loop with escalation — blocked_by: S3, S4
Files: new `L/scripts/fix.sh SLUG FINDINGS_FILE [--dry-run]`, `L/lib/fixloop.py`, `L/scripts/spawn.sh` (`--respawn`: requires existing state, worktree and branch; ownership-checks then kills/removes the old worker terminal and its watcher like close.sh does, keeps `baseSha`/`fix`/`plan`/`adoptedFrom` by merging into the state, starts the new Pi on the role's model in the same worktree and sends the brief), `L/tests/test_fix.py`.
Round = `fix.round + 1` (flock on the state): copy findings to `reviews/<slug>/findings-<round>.md`; record `{round, role, at, findings, fromHead: current HEAD}`; clear the done marker and verify result; ledger `running` item again; watcher `progress` event `fix round N (role)`. Rounds 1–2: `tell.sh` the worker: "Fix round N/4 … fix only these accepted findings, commit, run `<check>`, then report.sh done" + findings. Round 3: `spawn.sh --respawn --role impl-sonnet` with pinned brief + findings. Round 4: `--role complex`. Round 5+: no send; `fix.parked = true`, ledger `need` "`<slug>` failed 4 fix rounds" `--rec "revert the slice and re-scope it"`, watcher `failed` event `fix: parked after 4 rounds`, exit 3. Models via `pick-model.sh`.
Accept: `cd L/tests && timeout 120 python3 -m unittest test_fix`.

### S7a where.sh — blocked_by: S5, S6
Files: `L/lib/where.py`, `L/tests/test_lead_where.py`.
READY TO SHIP splits into `VERIFIED, WAITING FOR MERGE: a (3 ahead, 2h)` and `DONE, UNVERIFIED: b (verify failed: …, 40m), c (verifying)`; age from the done marker; live merged + clean workers → one line `merged and clean: x, y → /skill:close-all`; one `PLAN <name>: 3/6 verified, 2 running, 1 ready (plan.sh next <name>)` line per plan of this project; parked fix loops under NEEDS YOU. Watcher-misroute is covered by S3's event (shows as a worker `failed`).
Accept: `cd L/tests && timeout 120 python3 -m unittest test_lead_where`.

### S7b extension (footer, digest, plan hint, re-wake) — blocked_by: S2 (formats fixed in this plan; parallel with S4, S6)
Files: `files/home/.pi/agent/extensions/lead-inbox.ts`, `tests/lead-wake.test.mjs`, `tests/lead-inbox-footer.test.mjs` (or a new `tests/lead-quality.test.mjs`).
Footer: `ready` = unread done reports whose verify result is ok and whose head equals the done marker sha; others → `N unverified`. Digest finished line gets ` [verified]` / ` [unverified]` / ` [verify failed]`. When this project has plan files: digest tail adds `Plan <name>: N ready, M blocked. Run \`plan.sh next <name>\` to start the next ready tasks.` (pure `planHint(plans, verified)`). Self-check: pure `staleDone(workers, now, reminded)` → slugs whose latest event is a worker `done` ≥ 15 min old (`WAKE.staleDoneSec = 900`), registration still present and no `reviews/<slug>/verdict.md` newer than that done; `decideWake` wakes once per done event id (persisted `reminded` map), digest section `Waiting on you:`; counts toward the hourly cap and gates. No `any`.
Accept: `timeout 300 node --test tests/lead-*.test.mjs`.

### S9 end-to-end dry run — blocked_by: S7a, S7b
Files: `L/tests/test_lead_e2e.py`, `L/tests/bin/hc` (fake: `run` returns addresses and stores name/labels/cwd, `get` reports `app: pi`, `send` logs, `kill`/`rm`/`wait`), `L/tests/bin/pi` (no-op).
Temp git repo + temp state; plan A → (B ‖ C); `plan.sh next` spawns A; fake worker commits inside `files`, `report.sh done`, `verify.sh A` passes; `plan.sh next` spawns B and C (group, `--next`); B passes; C's check fails → `failed` event; `fix.sh C findings` → round 1, `tell.sh` send logged to C's Pi terminal (never `lw-c`); C fixes, done, verify passes; `plan.sh next` → `plan complete`. Prints a readable transcript (pasted in the final report).
Accept: `cd L/tests && timeout 300 python3 -m unittest -v test_lead_e2e`.

### S10 docs + lessons — blocked_by: S9 (Opus)
Files: `L/SKILL.md` (short; numbered question rounds with recommended answers; facts looked up by agents; verify/review/fix/plan/tell flow; never `hc send` a worker; lessons rule "a lesson repeated twice becomes a check or script"), `L/README.md`, `docs/agent-stack/LEAD.md`, `files/home/.pi/agent/skills/fsd/SKILL.md` (two-axis review, bug repro command, no sub-workers/reviewers in workers), `files/home/.pi/agent/skills/overnight/SKILL.md` (plan.sh + verify), new `L/scripts/lessons.sh [--project P] add SLUG "line" | show` (≤ 1 line per slug, `S/lessons/<project>.md`).
Accept: `timeout 900 bash L/tests/run.sh`.

## Review log (accept/reject per finding)

### S0 layout
- spec: reject | P2 | extensions/lead-inbox.ts:47 | comment path edit outside S0 file list | the S0 brief told the worker to fix `scripts/events.py` comment paths in extensions; it keeps the comment true.
- standards: none.

### S3 tell.sh + hidden watchers
- std: accept | P1 | prompt.sh:5 / tell.sh:27 | text starting with `-` is rejected (regression vs old `--text`) | real regression; shim passes `--`, tell.sh treats unknown dash words as text.
- spec: accept | P2 | tell.sh:23 | same root cause as above | merged with the P1.
- std: accept | P2 | watch.py:107 | EOF right after typed bytes drops the notice | cheap to fix, it is the incident path.
- std+spec: accept | P2 | test_tell.py / watch.py:549 | loop wiring (event + throttle) untested | extract a step function and test that the `failed` event lands.
- std: accept | P2 | tell.sh:49 | missing state exits 1, old prompt.sh exited 2 | keep the old contract (2 = usage/missing).
- std: accept | P2 | tell.sh:80 | hc send stderr leaks, breaks one-line errors | fold into the refuse line.
- spec: accept | P2 | test_tell.py:162 | test never has the watcher as the recorded address (the incident) | add that case + refusal when only the watcher is live.
- spec: accept | P2 | tell.sh:45 | ambiguous name reported as "no live terminal" | say "no unique live terminal".

### S8 test isolation guard
- std: accept | P1 | lead-inbox.ts assertTestSafe | missing target falls back to resolve() without symlink resolution; python resolves the existing prefix | make TS walk up to the nearest existing ancestor, same as python.
- std: accept | P2 | ledger.py main | `except OSError` around dispatch turns BrokenPipe into an error | catch StateGuardError only.
- std+spec: accept | P2 | test_state_guard.py | only events.py emit refusal is tested | one refusal test per call site (ledger.sh, report write_marker, write_worker_state).
- std: reject | P2 | snapshot_state.py | inbox not snapshotted | deliberate: live watchers append to the real inbox constantly; the guard in events._write_line covers it and is tested. Recorded here as the deviation.
- std: accept | P2 | test_state_guard.py | a regressed guard would make the test itself write the real inbox | pre-check the guard in-process and skip the subprocess if it would not refuse.
- std: accept | P2 | lib.sh real_state_root | `eval echo ~user` fallback | use python3 pwd, fail closed.
- spec: accept | P2 | lib.sh:228 stop_watcher_pid | unguarded rm of pid files | guard it.
- spec: accept | P2 | run.sh:35 | missing BEFORE snapshot compares against {} | report "no baseline snapshot" instead.

### S3b shared helpers_active
- spec+std: accept | P2 | watch.py:530 maybe_heuristic_notice | the idle-heuristic helpers branch is untested | add a test that reaches it.
- spec: accept | P2 | test_hc_watch.py:224 | dropped the "never resumes still gets its exit notice" case | port it with a fresh output file.
- spec: reject | P2 | test_lead_where.py:352 | edit outside the file list | the lead authorized it in the brief (env restore + move above __main__).
- std: accept | P2 | watch.py:530,582 | unreadable state → worktreePath '' → premature idle notice | fall back to the worktree path read at startup.

### S1 brief header + pinned base
- spec+std: accept | P2 | spawn.sh:151-165 | pinned brief written before `git worktree add` (orphan on failure) | pin after the add.
- spec+std: accept | P1 | spawn.sh / lib.sh write_worker_state | non-dry-run path and new state fields untested | add write_worker_state jq test + a fake-hc spawn test asserting the pinned file is sent.
- spec: accept | P2 | brief-header.v1.json:15 | schema allows leading `~`, code rejects it | align the pattern.
- spec: reject | P2 | PLAN.md | lead bookkeeping inside the slice commit | intentional; PLAN.md is the lead's log.
- std: accept | P2 | spawn.sh:62 | jq used before the dependency check | move the check up.
- std: accept | P2 | brief.py main | non-UTF-8 brief → traceback | one-line error, exit 2.
- std: accept | P2 | spawn.sh:196 | stored header has base "" | store the pinned header (base = sha).
- std: accept | P2 | brief.py pin | CRLF line loses `\r` | keep it.

### S2 verify
- spec+std: accept | P1 | verify.py dirty_paths | `.strip()` eats the first porcelain line's leading space → exclusions miss, path clipped | read raw output; test tracked ` M` files incl. `.changelog/pending.md`.
- spec: accept | P2 | report.py:191 | a second done while an old verify runs → `--bg` exits, old head's result wins, new head never verified | `--bg` on a busy lock leaves a `.rerun` flag; the running verify re-runs once at the end when HEAD moved.
- spec: accept | P2 | verify.py:4 | docstring says six checks | fix.
- std: accept | P2 | report.py:179 | wrapper timeout parsing differs from verify.py (+60 vs +30, ints only) | reuse `verify.default_timeout`, +30; `.out` log kept and documented.
- std: accept | P2 | report.py:187 / verify.py run_check | SIGTERM from `timeout` orphans the check's process group | trap SIGTERM and kill the group.
- std: accept | P2 | verify.py:316 | `communicate()` after kill has no timeout | 5 s, then close.
- std: accept | P2 | verify.py:549 | VerifyError in the auto run leaves no result and no event | in `--bg` mode write a not-ok result + `failed` event.
- std: accept | P2 | test_verify.py | report hook failure path untested | `report.sh done` with a failing check → `failed` event; unit test for the timeout parser.

### S4 review package
- spec+std: accept | P1 | review.py:117 | strict decoding: non-UTF-8 diff → traceback | decode bytes with "replace" (git + brief read); test with \xff bytes.
- spec: accept | P2 | review.py:223 | one over-cap file empties the Diff; `break` drops later small files | truncate a lone big file at a line boundary; `continue` past big ones.
- std: accept | P2 | review.py:329 | pack-number race overwrites | exclusive create, retry n+1.
- std: accept | P2 | review-pack.sh | no `set -euo pipefail` | add.
- std: accept | P2 | review.py brief_of | unreadable pinned brief shown as "no pinned brief" | say unreadable + path.
- std: accept | P2 | test_review_pack.py | rename, `--since` beats fix history, short fromHead untested | add tests.

### S7b extension
- spec+std: accept | P1 | lead-inbox.ts buildDigest/engine | stale lines unbounded in the tail; slice cuts the closing text and events; all stale marked reminded even when cut | cap at 3 + `+N more`; only printed ones are marked; ignore dones older than the wake start (no burst after deploy).
- spec+std: accept | P2 | lead-inbox.ts:1499 | `reminded` saved before async delivery resolves | move into commit.
- spec+std: accept | P2 | lead-inbox.ts:1459 | plan/stale I/O on every 3 s tick | stale up front (cheap), plan hints lazily only on a wake.
- std: accept | P2 | lead-quality.test.mjs | `lastDoneOf` edge cases untested | table test.
- std: accept | P2 | lead-inbox.ts | `reminded` never pruned | prune to current regs on save.

### S6 plans
- std P0 + spec P1: accept | plan.py _derive | a freshly spawned branch (at base, no commits) counts as merged → dependents start while it runs | merged only when the branch tip differs from the spawn baseSha or the worker is finished (done marker / state removed); fake spawn creates the branch; regression test.
- std: accept | P1 | test_plan.py | no test with a real branch at base | covered by the fix above.
- spec: reject | P2 | plan.py summary_line | adds `N blocked` beyond the brief | the brief was mine; blocked is useful and where.sh uses the same line. Brief amended.
- spec+std: accept | P2 | plan.py ls | ls locks and saves; one bad plan aborts all | ls refreshes in memory only; bad files get one line each.
- spec: reject | P2 | plan.py ROLE_MAX | 32-char role limit not in the brief | harmless sanity bound, mirrored in the schema.
- std: accept | P2 | plan.sh | no `set -euo pipefail` | add.
- std: accept | P2 | plan.py cmd_next | spawn under the flock without timeout | timeout (LEAD_PLAN_SPAWN_TIMEOUT, default 600 s) → failed spawn.
- std: accept | P2 | plan.py:648 | stuck plan (dep failed) only says "waiting" | print `blocked: <dep> failed; fix it or run plan.sh done`.

### S5 fix loop
- spec P0 + std P1: accept | fixloop.py record_round | saves the pre-respawn state, wiping the new terminal/role/model | reload state after respawn and merge only `fix`; test with a spawner that rewrites state.
- std: accept | P1 | spawn.sh:248 | respawn ownership check fails open on hc errors/ambiguous names → second Pi in the worktree | refuse unless hc says the old terminal is absent (exit 3).
- spec+std: accept | P1 | spawn.sh:236 | pinned brief overwritten before the ownership check; rounds stack | pin to temp, move into place after hc run succeeds; base brief kept separate (`briefs/<slug>.base.md`).
- std: accept | P2 | spawn.sh:257 | kills the worker before stopping its watcher → spurious `exited` notice | stop the watcher first.
- std: accept | P2 | fixloop.py:428 | spawn fails after the new terminal exists → round not recorded, retry kills the new worker | record the round when the state's terminal changed, and say so.
- std: accept | P2 | fix.sh | no `set -euo pipefail` | add.
- spec: reject | P2 | README.md | lines missing | the lead adds README lines itself (told the worker not to).
- spec: reject | P2 | spawn.sh `write_worker_state … || exit 1` | outside the brief | intentional: the S8 guard returns 1 there; continuing would spawn an unregistered worker.

### S7a where.sh
- std: accept | P1 | where.py:141 plan_lines | plan.refresh runs 2 uncached git calls per task on the main thread (slow /status, 60 s hangs) | derive plan statuses from where's cached branch/merge/head data; short timeouts.
- std: accept | P2 | where.py:391 | close-all line drawn as a sub-entry and dropped first by the cap | own line outside cap_section.
- spec+std: accept | P2 | where.py:762/790 | empty head disables the stale check → old pass shows as verified | head unknown → unverified.
- std: accept | P2 | where.py:863 | plan lines fall into "+N more"; complete plans print forever (never "nothing open") | plan lines first in RUNNING; hide complete plans.
- spec+std: accept | P2 | where.py:882 | previews moved from ready into RUNNING | put them back next to the verified section.
- spec: accept | P2 | where.py:120 | plan line hides failed tasks | add `N failed`.
- spec: accept | P2 | where.py:955 | two ready sections can exceed the budget; tail cut drops RUNNING and doubles the "+N more" note | budget both sections inside the old ready cap; one overflow note.
- std: accept | P2 | where.py:152 | `PLAN x: unreadable` names no fix | show the error + `(plan.sh ls)`.
- std: accept | P2 | where.py:148 | glob outside try crashes on an unreadable dir | wrap.
- std: accept | P2 | test_lead_where.py | truncation, dirty verified, legacy worker untested | add tests.
- lead (e2e transcript): accept | P2 | where.py | verified slugs are one entry each, so 3 slugs show "a, +2 more (ledger.sh render)" | join slugs on one line like the old READY TO SHIP (≤ 6 then `+N more`); overflow hint `where.sh --max-lines 40`, not ledger.sh.

### S9 e2e + S10 docs/lessons
- spec+std: accept | P1 | test_lead_e2e.py:339 | step 12 can never fail (`startswith("PLAN ")` never matches) | assert the where.sh output unconditionally (after the S7a fix: verified line lists a, b, c; a complete plan is hidden).
- spec: accept | P2 | LEAD.md item 6 | does not say "never hc send a worker" | fixed by the lead.
- spec: reject | P2 | e2e_bin/ vs tests/bin | path differs from PLAN | deliberate (brief): tests/bin/hc is shared by other suites.
- std: accept | P2 | lessons.py:215 | text starting with `-` is parsed as an option | accept `--` and dash text; test.
- std: accept | P2 | e2e_bin/hc | bare dict/list annotations | type them.
- std: accept | P2 | SKILL.md §4 | lost the `--no-watch` guidance for chat/advisor terminals | fixed by the lead.

## Subagent runs

| Model | Runs |
| --- | --- |
| worker-oc (DeepSeek V4.1 Flash) | 24 (13 slice implementations + 11 fix rounds; every slice closed in fix round 1, none needed round 2, none reverted) |
| reviewer-sonnet | 24 (2 per slice: S0, S3, S8, S3b, S1, S2, S4, S7b, S6, S5, S7a, S9+S10) |
| Opus (lead) | planning, briefs, verification, glue edits (TS guard root, digest title budget, verify "no output", test path after merge), docs |

## Result

All slices done. `bash L/tests/run.sh` → 23 ok, 0 failed, 1 known (test_hc_watch 15 failures + 1 error, down from 18 + 1 on master), `real-state untouched` ok. `node --test tests/*.test.mjs` → only `pi-cheap-compact` (missing `jiti`) fails, as on master. `tests/run-tests.sh` 18/18.

## Fix round 1 (lead review: spec ✓, standards "merge after one fix")

Done exactly as `FIX-round1.md`, through 5 DeepSeek runs (A plans, B verify, C reported sha, E test isolation, F locked state) + Opus (shims, docs, gitignore):
1. `plan.sh add` refuses a slug whose `worktree/<slug>` exists. 2. No brief header → `unverified (no brief header)`, no `failed` event; research/review need no commits. 3. `report.sh --sha` stores the full sha; the extension also matches by prefix. 4. Exec shims `scripts/{events,ledger,report,where}.py` (import refused). 5. Snapshot covers the whole watcher tree minus live real workers' files; watch.py writes guarded; `test_run_sh_guard.py`. 6. `.rerun` re-checked after unlock; wrapper = 2 × check timeout + 60. 7. `git status --porcelain -z`. 8. Spawn failing after the branch exists → task `failed` with a reason. 9. `update_worker_state` (flock) shared by adopt, watch.sh --lead, spawn merges and fix.sh (child skips the lock it already holds: no respawn deadlock). 10. SKILL.md: fix-round review is the lead's job; `.ruff_cache/` ignored.
Result: `run.sh` 25 ok, 0 failed, 1 known (test_hc_watch 15/1); real-state untouched ok.

## End-to-end dry run transcript (`cd L/tests && python3 -m unittest -v test_lead_e2e`)

```
added a to demo-plan (1 tasks)
$ plan.sh add demo-plan --slug b --brief $T/briefs/b.md --blocked-by a --group bc
added b to demo-plan (2 tasks)
$ plan.sh add demo-plan --slug c --brief $T/briefs/c.md --blocked-by a --group bc
added c to demo-plan (3 tasks)
$ plan.sh ls demo-plan
demo-plan: 0/3 verified, 0 running, 1 ready, 2 blocked, 0 failed
a  pending  role=impl group=- after=-
b  pending  role=impl group=bc after=a
c  pending  role=impl group=bc after=a
$ plan.sh next demo-plan
sent to a (t1)
started a (impl)
waiting b (after a)
waiting c (after a)
$ plan.sh next demo-plan
waiting b (after a)
waiting c (after a)
nothing ready; running: a
$ report.sh done a finished
ok: recorded (done); no lead terminal is registered for a
$ verify.sh a
verified: a (1 ahead of 6da5da2, check 0.003s)
$ plan.sh next demo-plan
sent to b (t2)
sent to c (t3)
started b (impl, bc)
started c (impl, bc)
$ report.sh done b finished
ok: recorded (done); no lead terminal is registered for b
$ verify.sh b
verified: b (1 ahead of 6da5da2, check 0.003s)
$ report.sh done c finished
ok: recorded (done); no lead terminal is registered for c
$ verify.sh c
verify failed: c: check failed (rc 1): no output
$ where.sh
VERIFIED, WAITING FOR MERGE: a (1 ahead, 0m), b (1 ahead, 0m)
DONE, UNVERIFIED: c (verify failed: check failed (rc 1): no output, 0m)
RUNNING: PLAN demo-plan: 2/3 verified
$ review-pack.sh c
$T/state/reviews/c/pack-1.md
$ fix.sh c $T/findings.md
fix round 1/4 for c: sent to the worker (impl)
$ report.sh done c fixed
ok: recorded (done); no lead terminal is registered for c
$ verify.sh c
verified: c (2 ahead of 6da5da2, check 0.005s)
$ review-pack.sh c
$T/state/reviews/c/pack-2.md
$ plan.sh next demo-plan
plan complete: demo-plan
$ plan.sh ls demo-plan
demo-plan: 3/3 verified, 0 running, 0 ready, 0 blocked, 0 failed
a  verified  role=impl group=- after=-
b  verified  role=impl group=bc after=a
c  verified  role=impl group=bc after=a
$ where.sh
VERIFIED, WAITING FOR MERGE: a (1 ahead, 0m), b (1 ahead, 0m), c (2 ahead, 0m)
ok
```
