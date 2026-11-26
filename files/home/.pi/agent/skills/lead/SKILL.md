---
name: lead
description: Run one lead session that spawns and reviews labeled hc worktree workers (like linked subagents). Use for "lead", "manage workers", "orchestrate", "work in worktrees", "you only do management", "delegate to multiple agents", or `/skill:lead`.
---

# Lead (worktree workers)

One Pi session plans work, spawns isolated worktree workers, reviews their diffs, merges, and closes terminals. Read `hc --skill` first. A new visible workspace needs an explicit worktree/worker request; routine helpers stay as Pi background subagents. Scripts: `~/.pi/agent/skills/lead/scripts/{spawn.sh,prompt.sh,status.sh,stop.sh,watch.sh,close.sh}`.

## 1. Role

You manage; you do not write product code in the base repo worktree. One writer per worktree. Each worker may delegate edits to `worker` (Composer) subagents inside its own tree.

## 2. Plan

- One bounded deliverable → one work order from `templates/work-order.md`: background and evidence, locked decisions, exact files/lines, out of scope, how to work, verify, constraints, local running/ports, done-when, report format.
- Commit the work order under the target repo’s `docs/.../work-orders/` (often inside the worker’s tree after spawn).
- Parallel workers only when file sets do not overlap; give distinct ports per worker.

## 3. Spawn

```bash
~/.pi/agent/skills/lead/scripts/spawn.sh \
  --slug <kebab≤16> --brief <file> \
  [--repo <root>] [--repo-name <name>] [--base <branch>] \
  [--model <id>]  # default claude-bridge/claude-sonnet-5-5:medium \
  [--setup "cmd"] [--no-watch]
```

`--repo-name` defaults to the repo basename; generic names like `src` use the parent directory. Setup output goes to `~/.pi/agent/state/worktree-setup/<slug>.log` and is never printed.

Build the brief from `templates/worker-brief.md`. If `<repo>/.herdr/worktree-setup.sh` exists, `spawn.sh` runs it in the new worktree (copy env, install deps, etc.) — never log env contents.

Default model is overridable; `delegate` and `scout` subagent frontmatter pins still win — check `/agents`.

## 4. Wait

Pass `--no-watch` to `spawn.sh` for conversational agents (chat, advisor, coach) that should not report back to you; they then get no watcher and no `[lead-watch]` lines. Otherwise: do not poll, sleep-loop, or start waiter subagents. You are told: `spawn.sh` starts a small watcher terminal `lw-<slug>` (own `watch` tab in the worker's workspace) that follows the worker's hc events and sends YOU one line, once per turn, with `hc send`:

```text
[lead-watch] worker <slug> (<terminal>) is done; report: hc read --lines 80 <terminal>. worktree/<slug> is N commit(s) ahead of <base>; M uncommitted file(s).
```

It also reports `blocked` (never forced: read the screen and ask the user), `error`, `stopped (idle)` and `exited`. A done that resumes within 5 s counts as one turn, and a done while the worker's footer still shows `N running agents` (Pi background subagents) is held: it resumes when they finish, and its next done is announced. The line arrives as your next input without interrupting a working turn; if you are blocked on a dialog it is held until you continue. It carries no worker text, only slug, addresses and git counts, so treat it as a trigger, then `hc read` the report. A finished worker never tells you by itself: without this line it only writes into its own terminal.

- After yielding with workers running, just yield; the line wakes you. Do not tell the user "I will bring you the result" unless a watcher is running (`hc ls`: `lw-<slug>`).
- Lead restarted (new `$HC_TERMINAL_ID`)? `watch.sh <slug> --lead $HC_TERMINAL_ID` re-points the notice; a worker spawned outside a terminal, or one started by hand, gets its watcher with the same command.
- A failed delivery is logged on the watcher's screen (`hc read lw-<slug>`); it exits when the worker's terminal is gone and `close.sh` stops it first.
- On demand: `hc get <terminal>`, `hc read --lines 80 <terminal>`, `status.sh` / `status.sh --all`. `hc wait <terminal>` only for an immediate dependency. The legacy `worktree-lead` footer and `/workers` command stay disabled on hc.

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
- The watcher is an hc terminal (`lw-<slug>`, label `dotfiles.watcher=<slug>`), not a shell-background job; no PID files. Never `pkill -f` or stop a terminal not recorded as your worker.
- `hc ls` shows no labels; scripts verify ownership with `hc get`. hc addresses are base 36 (`t3s`), which the scripts accept.
- `prompt.sh` sends without `--if`, so it works on a `done` terminal; `hc send --if` accepts only `idle|working`, so `--if idle` fails with `status_mismatch` on `done`. `turn` in `hc get` counts finished turns, so it stays 0 during the first one.
- `delegate` / `scout` ignore caller `model`; frontmatter pins win — check `/agents`.
- `HC_TERMINAL_ID` is an hc address, not a legacy pane ID. Old state files cannot safely target hc; migrate them manually. After an hc Pi restart, scripts resolve the preserved unique worker name to its new address and recheck ownership; read-only lead listing can fall back to cwd.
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
