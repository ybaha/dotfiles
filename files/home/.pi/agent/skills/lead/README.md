# Lead skill map

One Pi session plans work, spawns isolated worktree workers and reviews their diffs.
Rules and flow live in `SKILL.md`; the end-to-end reference is `docs/agent-stack/LEAD.md`.

Public paths in `scripts/` never move; `watch.py` stays in `scripts/` because watcher PIDs are
validated by its exact path. Python modules live in `lib/` and are imported or exec'd by the
wrappers below; nothing outside this skill calls them by path.

## Commands (`scripts/`, public and stable)

- `spawn.sh` — create a worktree + labeled hc Pi worker, register state, start the watcher (`--dry-run` prints the plan). It validates the brief header, branches from the pinned `base_sha` and sends `W/briefs/<slug>.md`.
- `prompt.sh` — send one message from a file or `--text` to a running worker.
- `status.sh` — full open picture for this lead (`--all`), unread inbox (`--inbox [--peek]`), or adopt orphaned workers (`--adopt`).
- `where.sh` — catch-up view: workers, ledger sections and next actions (thin wrapper for `lib/where.py`).
- `ledger.sh` — per-project decision ledger: `add`, `answer`, `park`, `undo`, `done`, `ls` (thin wrapper for `lib/ledger.py`).
- `report.sh` — worker → lead report, one validated inbox event: `done | need | failed | progress` (wrapper for `lib/report.py`). A `done` also starts `verify.sh --bg` detached (`LEAD_VERIFY_AUTO=0` turns that off).
- `verify.sh` — check a worker's worktree before trusting `done`: commits ahead of the pinned base, a clean tree, every changed path inside the brief's `files`, and the brief's `check` in the worktree (`SLUG [--timeout SEC] [--bg]`; exit 0 verified, 1 failed, 2 usage). `W/verify/<slug>.out` holds the background run's own output, `W/verify/<slug>.log` the check output.
- `report-done.sh` — deprecated shim: `--slug S [--sha X] [--note TEXT]` becomes `report.sh done`.
- `close.sh` — close an approved worker with checks; keeps worktree and branch (`--force`, `--remove-worktree`).
- `stop.sh` — stop a worker's Pi process without removing the registration (`SLUG [--grace S]`).
- `watch.sh` — start the completion watcher for one worker: typed inbox events, never types into the lead.
- `watch-gc.sh` — list watcher PIDs; stop orphans only, never `pkill`/`killall`.
- `feed.sh` — read-only live view of one lead's inbox events.
- `qa-slot.sh` — run a command while holding one of N flock slots, so browser/e2e runs never overlap.
- `pick-model.sh` — print the model for a role from `roles.conf`, with the OpenCode Go quota fallback.
- `reap-orphans.sh` — dry-run (or `--kill`) terminals whose worktree folder is gone.
- `lib.sh` — sourced bash helpers (state dirs, worker state, inbox append, feed, adopt, `guard_state_write`); keeps `watch.py`'s path.
- `watch.py` — the completion watcher itself: `hc events`, stall watchdog, typed inbox events, `remind notify`.

## Library (`lib/`, python)

- `events.py` — inbox event v1: draft/validate/append (the only inbox writer) and `emit` CLI.
- `brief.py` — the brief's front matter: `parse`, `validate_for_spawn`, `pin` (base sha), `to_dict`, `glob_match` for `files`, and the `check`/`pin` CLI that `spawn.sh` calls.
- `ledger.py` — per-project ledger document: flocked atomic JSON, numeric ids, `ls --json` for other tools.
- `report.py` — worker report CLI behind `report.sh`: detects slug/lead/git counts and writes the done marker.
- `verify.py` — verifier behind `verify.sh`: base/head, ahead, dirty, files-outside-the-brief and the `check` run under a timeout; writes `W/verify/<slug>.json` + `.log` atomically under a per-slug flock (a `--bg` run that finds the lock busy queues `<slug>.rerun`, which the live run turns into one more pass when the head moved), emits the `progress`/`failed` watcher event, and exposes `status(root, slug, head)` for other tools.
- `where.py` — catch-up view behind `where.sh`: workers, ledger, unread events, next actions.
- `statepath.py` — the state guard: `guard_write` raises `StateGuardError` when a test run (`PI_LEAD_TEST=1`) would write the real `~/.pi/agent/state`; `real_state_root()` comes from passwd, not `$HOME`.

## Templates (`templates/`)

- `worker-brief.md` — the brief sent to a worker: front-matter header (`slug`, `files`, `check`, `kind`, …), context, scope, rules, how to report back.
- `work-order.md` — work-order shape for a slice (`branch`, `files`, `accept`).
- `review-checklist.md` — lead's review pass before merging a worker's diff.
- `review-spec.md` — reviewer prompt, spec axis: does the change do exactly its slice.
- `review-standards.md` — reviewer prompt, standards axis: correctness, typing, errors, tests, conventions.
- `STATUS.md` — short status block a worker keeps in its worktree.

## Schemas (`schemas/`)

- `inbox-event.v1.json` — the v1 inbox event, shared by `lib/events.py` and `extensions/lead-inbox.ts`.
- `brief-header.v1.json` — the brief header as `lib/brief.py to_dict` emits it (the shape `spawn.sh` pins and `verify` reads).
- `verify-result.v1.json` — one `verify.sh` result as `lib/verify.py to_dict` writes it (`ok`, `head`, `base`, `ahead`, `dirty`, `kind`, `limited`, `outside`, `check`, `reasons`).

## Other

- `roles.conf` — role → model map read by `pick-model.sh` and `spawn.sh --role`.

## Tests (`tests/`)

- `run.sh` — the one entry point: every python suite, every shell suite, `bash -n` on `scripts/*.sh`, and the node `lead-*.test.mjs` suites from the repo checkout. `--quick` skips `test_hc_watch`. It exports `PI_LEAD_TEST=1` with every state dir under one temp dir, and ends with `real-state untouched`.
- `_isolate.py` — imported first by every python suite: marks the run as a test and points `WORKTREE_WATCHERS_DIR`, `LEDGER_DIR` and the `LEAD_*_DIR` vars at one temp dir.
- `snapshot_state.py` — writes/compares path+mtime+size of the real `ledger/ plans/ reviews/ lessons/` and `worktree-watchers/*.json`; proves no suite touched them.
- `test_state_guard.py` — the guard refuses the real state dir from python, `lib.sh` and the `events.py emit` CLI, and permits temp paths.
- `test_brief.py` — brief header parse/validate/pin, `glob_match`, the schema/field agreement and the `brief.py` CLI.
- `test_verify.py` — verify ok/failed cases (no commits, dirty, outside globs, check rc, timeout, research, no header limited), `--bg` lock and its rerun queue, SIGTERM taking the check down, `--bg` recording a failure instead of staying silent, `status`, the schema agreement, the report wrapper timeout, and `report.sh done` starting or skipping verify.
- `test_spawn_roles.sh` — dry-run role/model map, header-provided role and group, conflicting flags, invalid-header error.
