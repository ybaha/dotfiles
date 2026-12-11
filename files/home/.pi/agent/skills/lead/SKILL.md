---
name: lead
description: Run one lead session that spawns and reviews labeled hc worktree workers (like linked subagents). Use for "lead", "manage workers", "orchestrate", "work in worktrees", "you only do management", "delegate to multiple agents", or `/skill:lead`.
---

# Lead (worktree workers)

One Pi session plans work, spawns isolated worktree workers, reviews their diffs, merges, and closes terminals. Read `hc --skill` first. A new visible workspace needs an explicit worktree/worker request; routine helpers stay as Pi background subagents. Scripts: `~/.pi/agent/skills/lead/scripts/{spawn.sh,prompt.sh,status.sh,where.sh,ledger.sh,stop.sh,watch.sh,close.sh,report-done.sh,watch-gc.sh}` (`watch.py` is the watcher; `tests/` holds its unittests). `/status` = full open picture; `/inbox` = unread worker events only (`status.sh --inbox [--peek]`).

## 1. Role

You manage; you do not write product code in the base repo worktree. One writer per worktree. Each worker may delegate edits to `worker` (Composer) or `worker-oc` (OpenCode Go) subagents inside its own tree.

## 2. Plan

- One bounded deliverable → one work order from `templates/work-order.md`: background and evidence, locked decisions, exact files/lines, out of scope, how to work, verify, constraints, local running/ports, done-when, report format.
- Commit the work order under the target repo’s `docs/.../work-orders/` (often inside the worker’s tree after spawn).
- Parallel workers only when file sets do not overlap; give distinct ports per worker.

## Session hygiene

- Keep a `STATUS.md` (from `templates/STATUS.md`) updated at every merge.
- Compact around 150k tokens.
- Start a fresh lead for a new phase and read `STATUS.md` first.

## Ledger and /status

- No decision question goes to the founder without `ledger.sh add need "..." --rec "..." --unblocks "..."` first. In chat show only NEW items, numbered with their ledger ids, each with the recommended answer in brackets, then the line: `Reply like: ok 1 3, park 2, defaults for the rest`. On the founder's reply run `ledger.sh reply "<their words>"`.
- Ask ONLY for: spending money or quota beyond the plan, public statements/publishing, production changes or deploys, irreversible or destructive actions, credentials/access, personal-data decisions, tasks only the founder can do (`only-you`). Everything else: the lead decides, records `ledger.sh add decided "..."` with a one-line undo note, and moves on.
- At the start of each lead reply after a long gap, or when asked "where are we", use `where.sh` output (`/status`), not memory.
- Mark `running` items when an advisor/worker is started and `done` when finished; park with a revive condition (`ledger.sh park ID --revive "..."`) instead of dropping.

```bash
ledger.sh [--project P] ls|add|answer|park|undo|done|reopen|reply|render
where.sh [--project P]   # /status — all open work
status.sh --inbox        # /inbox — unread worker events only
```

Footer (lead TUI): `N need you · N running · N ready` (zeros omitted; ledger open `need`/`only-you` count toward need you).

## 3. Spawn

```bash
~/.pi/agent/skills/lead/scripts/spawn.sh \
  --slug <kebab≤16> --brief <file> \
  [--repo <root>] [--repo-name <name>] [--base <branch>] \
  [--role impl|impl-sonnet|complex|review|mech]  # default impl; table in roles.conf \
  [--model <id> --allow-model-override]  # exception only; prints a warning \
  [--setup "cmd"] [--no-watch] [--dry-run]
```

Roles (`roles.conf`, resolved by `scripts/pick-model.sh`): `impl` DeepSeek V4.1 Flash high on OpenCode Go (default; flat subscription, so use it first), `impl-sonnet` Sonnet high, `complex` Opus high, `review` Sonnet high, `mech` MiniMax M3.1 Flash medium, `oc` = `impl`. When OpenCode Go is below 15% left (5h or 7d), `impl` falls back to Sonnet with a note. Pick `impl-sonnet` up front for subtle UI/UX, security, data migrations, unclear specs, or when a DeepSeek attempt already failed review; `complex` for architecture. Every `impl` result gets a Sonnet review. `--dry-run` prints the resolved role/model/path/branch and creates nothing.

`--repo-name` defaults to the repo basename; generic names like `src` use the parent directory. Setup output goes to `~/.pi/agent/state/worktree-setup/<slug>.log` and is never printed.

Build the brief from `templates/worker-brief.md`. If `<repo>/.herdr/worktree-setup.sh` exists, `spawn.sh` runs it in the new worktree (copy env, install deps, etc.) — never log env contents.

Pick the model by `--role`, not `--model`. `delegate` and `scout` subagent frontmatter pins still win — check `/agents`.

## 4. Wait

Pass `--no-watch` to `spawn.sh` for conversational or founder-driven terminals (chat, advisor, `demo-preview`-style direct chat) that must not ping you every turn. Attach a watcher later with `watch.sh <slug> --lead $HC_TERMINAL_ID` only for lead-owned implementation workers.

Otherwise: do not poll or sleep-loop. Nothing from workers or watchers enters your chat by default. `spawn.sh` starts watcher `lw-<slug>`, which appends every event to an inbox (`~/.pi/agent/state/worktree-watchers/inbox/<slug>.jsonl`; kinds `done idle blocked error exited stall nudged`; one-line summary, no worker text) and, once per lead, one read-only feed terminal `feed-<lead>` (its own tab next to you, `feed.sh`) that shows those events live.

- **Where things show up** — footer `N need you · N running · N ready`; `/status` (`where.sh`: ledger plus hard facts); `/inbox` (`status.sh --inbox`, unread events, marks them seen; `--peek` does not); the feed tab; Telegram/desktop for `blocked`, `error` or an unexpected `exited` (one `remind notify` line, at most one per worker per 30 min); and a hidden one-line note appended to each founder message (not displayed, system prompt untouched). Full table: `docs/agent-stack/LEAD.md`.
- `done` comes from the worker's `report-done.sh --slug <slug>` (the last action of every brief; it writes the marker `done/<slug>.json` and the inbox event). `idle` is heuristic (idle, no marker, no background agents, quiet ≥ `LEAD_WATCH_QUIET_SEC`, default 300s; an identical repeat is not recorded twice). An `exited` after a done report is silent.
- **Stall watchdog** — status `working` (or idle/done with a dirty tree and no marker) and no commit/dirty-file change/status change for `LEAD_STALL_MIN` (45) min → `stall` event; if the turn ended (idle/done) ONE nudge is sent per episode to the worker (`nudged` event). Never nudges working/blocked terminals.
- **Wake mode** (`spawn.sh --wake`, or `watch.sh <slug> --wake`; `--no-wake` clears it; default off) restores the old chat pushes for that lead: a batched digest line and `[lead-watch] <slug> NEEDS YOU: …`, both typed into your terminal with `hc send` (so Pi sees them as user input). Use it only for unattended runs (`/skill:overnight`) where the lead must be woken by workers.

When a worker finishes, read its report on demand: `/status` or `/inbox`, then `hc read --lines 80 <terminal>`. A done while the footer still shows `N running agents` is held until they finish. `watch-gc.sh [--kill]` lists stale watchers (and inbox files without a worker) by PID file; `status.sh` shows watcher liveness. Watchers exit when the worker is gone, after `close.sh` (stops by PID, removes that worker's inbox and status), or TTL `LEAD_WATCH_TTL_SEC` (default 12h).

- After yielding with workers running, just yield. Do not tell the user "I will bring you the result" unless a watcher is running (`hc ls`: `lw-<slug>`); the founder sees results in the footer and `/status`, you see them on the next founder message (hidden note) or when you run `where.sh`.
- Lead restarted (new `$HC_TERMINAL_ID`)? `watch.sh <slug> --lead $HC_TERMINAL_ID` re-points the registration; a worker spawned outside a terminal, or one started by hand, gets its watcher with the same command.
- A failed notification is logged on the watcher's screen (`hc read lw-<slug>`); it exits when the worker's terminal is gone and `close.sh` stops it first.
- On demand: `hc get <terminal>`, `hc read --lines 80 <terminal>`, `status.sh` / `status.sh --all`. `hc wait <terminal>` only for an immediate dependency. The legacy `worktree-lead` footer is removed; its `/workers` command stays gone.

## 5. Review

Follow `templates/review-checklist.md`. Send corrections via:

```bash
~/.pi/agent/skills/lead/scripts/prompt.sh <slug> (--file f | --text "msg")
```

`spawn.sh` uses `git worktree add` (honoring `--base`) then `hc run --bg --no-parent` with herdr/ovis grouping labels. It preserves the caller-resolved Pi bin in PATH, records the returned terminal address, waits for readiness (up to three `hc wait`s), checks observed Pi status, starts the watcher, then calls `prompt.sh`. This submits once via `hc send`; it never forces blocked dialogs or automatically resends uncertain input. Inspect `hc read` before retrying.

## 6. Integrate

**Pre-merge ownership gate:** `git diff --name-only <base>...worktree/<slug>` must match the brief's assigned files; stop and ask on anything outside ownership. After merge, diff against the integration base and confirm no other lane's work was reverted (past merges deleted other lanes' specs/files).

Merge `worktree/<slug>` into base with `git merge --no-ff`. Rerun full checks and production build on combined code. Ask the user before push or deploy. Watch web/API deploy compatibility when services ship separately.

Worker final reports: **verified / failed / skipped / environment-dependent**, with exact commands and base branch.

## 7. Stop and close

Interrupt: `stop.sh <slug> [--grace S]` (wait, then tell the lead to `close.sh` or kill). `status.sh` flags **LONG-RUNNING** when elapsed minutes exceed `LEAD_MAX_WORK_MINUTES` (default 90). If a worker ignores `stop.sh`, close its terminal; before spawning a replacement, check whether the branch is already merged.

```bash
~/.pi/agent/skills/lead/scripts/close.sh <slug> [--force]
```

Refuses an unmerged branch or dirty worktree unless `--force`, and always verifies terminal cwd and `dotfiles.worker` ownership. It uses `hc kill` then `hc rm` only for that explicitly approved terminal. It removes registration but retains the worktree and branch: deletion/moving of existing `~/.herdr/worktrees` directories is not authorized. `--force` does not bypass ownership or authorize filesystem deletion.

## 8. Gotchas

- On setup/start/readiness failure, worktree/state may remain. Inspect before retrying; do not automatically delete branches/directories.
- The watcher is `lw-<slug>` (hc) running `watch.py`; it records `~/.pi/agent/state/worktree-watchers/watch-pid/<slug>.pid`. Stop it with `close.sh` or `watch-gc.sh --kill`, never `pkill`/`killall`. Restart watchers after script updates so they load new code (`close.sh` stops one by PID; `watch.sh <slug>` starts it again; old watchers keep the old chatty behaviour until then; the `wake` flag is read live).
- Inbox state lives under the watcher state dir (`inbox/`, `inbox-seen/`, `status/`, `digest/`, `notified/`); `close.sh` and `watch-gc.sh --kill` remove only a slug's own files. `inbox-seen` cursors are line counts per lead terminal (`$HC_TERMINAL_ID`).
- `hc ls` shows no labels; scripts verify ownership with `hc get`. hc addresses are base 36 (`t3s`), which the scripts accept.
- `prompt.sh` sends without `--if`, so it works on a `done` terminal; `hc send --if` accepts only `idle|working`, so `--if idle` fails with `status_mismatch` on `done`. `turn` in `hc get` counts finished turns, so it stays 0 during the first one.
- `delegate` / `scout` ignore caller `model`; frontmatter pins win — check `/agents`.
- `HC_TERMINAL_ID` is an hc address, not a legacy pane ID. Old state files cannot safely target hc; migrate them manually. After an hc Pi restart, scripts resolve the preserved unique worker name to its new address and recheck ownership; read-only lead listing can fall back to cwd.
- Do not poll workers with recurring subagents or `stuck-check.sh` loops. Each run wakes the lead and fills its chat (a postmixr lead ran one every 30 min, 83 times). The watcher's stall nudge and `status.sh --inbox` replace it; `schedulingEnabled` is false in `subagents.json`.
- Shared services and ports belong to other projects — never stop them.
- No secrets in briefs or work orders.
- One writer per worktree; ask before push/deploy.

## Templates

- `templates/work-order.md`
- `templates/worker-brief.md`
- `templates/review-checklist.md`

## See also

- `/skill:worktree` — single worktree from the current session
- `docs/agent-stack/HC.md` in dotfiles — terminal/label model and migration mapping
