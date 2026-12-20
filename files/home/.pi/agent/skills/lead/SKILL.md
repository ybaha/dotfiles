---
name: lead
description: Run one lead session that spawns and reviews labeled hc worktree workers (like linked subagents). Use for "lead", "manage workers", "orchestrate", "work in worktrees", "you only do management", "delegate to multiple agents", or `/skill:lead`.
---

# Lead (worktree workers)

One Pi session plans work, spawns isolated worktree workers, verifies and reviews their diffs, merges, and closes terminals. Read `hc --skill` first. A new visible workspace needs an explicit worktree/worker request; routine helpers stay as Pi background subagents. Scripts live in `~/.pi/agent/skills/lead/scripts/` (`README.md` = one line per file; `tests/run.sh` runs every test). Reference for events, wake and state: `docs/agent-stack/LEAD.md` in dotfiles.

## 1. Role

You manage, verify and judge; you do not write product code in the base worktree. One writer per worktree. A worker may use edit subagents inside its own tree, but never spawns worktree workers or reviewer agents of its own.

## 2. Plan

- Read `~/.pi/agent/state/lessons/<project>.md` first (`lessons.sh show`). A lesson that shows up twice becomes a check, a script or a brief rule, not another line of text.
- Look facts up yourself (code, git, docs, quota). Ask the founder only real choices, in **numbered rounds**: each question has a recommended answer, so "yes" accepts them all. Record each with `ledger.sh add need "…" --rec "…"` first.
- One bounded deliverable → one brief from `templates/worker-brief.md`. Its front matter is the contract: `slug`, `files` (globs the worker may touch), `check` (one command that proves it), `blocked_by`, `group`, `role`, `kind` (`code` | `research`). `spawn.sh` validates it and pins `base` to a SHA. Bug tasks start with one command that reproduces the failure. Write paths repo-relative: `spawn.sh` adds the worktree path, and the `worker-guard` extension blocks writes into the main checkout.
- Start a worker as soon as its brief is ready. Background prep (crawls, downloads) never holds it back unless the brief truly needs that output — a worker can start on partial data.
- Several slices: a plan with dependencies. `plan.sh add <plan> --slug S --brief F [--blocked-by a,b] [--group G] [--role R] [--merge-required]`, then `plan.sh next <plan>` starts every task whose dependencies are verified (idempotent; it passes `--group`/`--next`). `plan.sh ls [<plan>]`, `plan.sh done <plan> <slug>` (manual).
- Parallel workers only when `files` do not overlap; distinct ports per worker.

## 3. Spawn

```bash
spawn.sh --slug <kebab≤16> --brief <file> [--repo <root>] [--base <branch>] \
  [--role impl|impl-ds-api|impl-sonnet|complex|review|mech] [--group <name> [--next]] [--no-watch] [--dry-run]
```

Roles come from `roles.conf` via `pick-model.sh` (`impl` = DeepSeek on OpenCode Go, falls back to `impl-ds-api` under 15 % quota and then to `impl-sonnet` when no direct-API key exists; `impl-ds-api` = DeepSeek on the direct API, paid per token, also the route to use when the founder asks for DeepSeek on API instead of OC; `impl-sonnet` for subtle UI/security/migrations or after DeepSeek failed review; `complex` = Opus for architecture). Header `role`/`group` apply when the flag is absent; a conflicting flag is an error. `--model X --allow-model-override` is the exception. `<repo>/.herdr/worktree-setup.sh` runs in the new worktree (log in `state/worktree-setup/`, never printed).

Run `spawn.sh` bare: never pipe it through `tail`/`head`, which hides its exit status and the line that matters. Its last line is `started=yes`, or `ERROR: <slug> did not receive its brief (<reason>); run: tell.sh <slug> --file <pinned brief>` — then the worktree and terminal exist but no work started.

## 4. Wait (auto-wake)

Pass `--no-watch` for chat, advisor or founder-driven terminals (attach later with `watch.sh <slug> --lead $HC_TERMINAL_ID`). Otherwise do not poll, sleep-loop or promise to "bring the result": after spawning, yield. Workers end with one `report.sh done|need|failed "…"`. A `done` starts `verify.sh` in the background. `lead-inbox.ts` wakes you with **one hidden message** when it matters: a `need`, `failed` (including `verify: …` failures), `stalled`, unexpected `exited`, a solo or `--next` done, the done that completes a group, the last worker finishing, and once more for a done you left unreviewed for 15 min. With a plan, the wake says how many tasks are ready: run `plan.sh next <plan>`. `/autowake off|on` or `LEAD_AUTOWAKE=0` switch it off.

When you tell a finished or parked worker to wait, run `hold.sh <slug>` (`off` to release): the watcher then sends no "You look stalled" nudge and logs no stall for it. `spawn.sh` refuses past `LEAD_MAX_WORKERS` (default 8) live workers unless `--allow-over-cap`, and warns when an `impl` (DeepSeek) lane's brief looks art/UI/visual-heavy: use `--role complex` (or `impl-sonnet`) for those up front instead of restarting later.

Footer: `N need you · N running · N ready · N unverified` — **ready means verified**.

## 5. Verify, review, fix

1. **Verify** (automatic on done, or `verify.sh <slug>`): commits ahead of the pinned base (none for `research`), clean tree, every changed file inside `files`, `check` passes under a timeout. A failure is a `failed` event. Never review or merge an unverified slice.
2. **Review on two axes**: `review-pack.sh <slug>` writes ONE file (brief, base, log, stat, capped diff, verify result) under `state/reviews/<slug>/pack-<n>.md`. Run two `reviewer-sonnet` subagents in parallel with `templates/review-spec.md` and `templates/review-standards.md` and that pack only. For every finding append one line to `state/reviews/<slug>/verdict.md`: `- accept|reject | P1 | file:line | finding | reason`.
3. **Fix loop** with the accepted findings in a file: `fix.sh <slug> <findings>`. Rounds 1–2 go to the same worker, round 3 respawns it on `impl-sonnet`, round 4 on `complex`, then it is parked (ledger `need`, `failed` event): revert or re-scope. Each round re-runs verify on the next done. **The review of a fix round is your job**: `fix.sh` only records the round's start head, so `review-pack.sh <slug>` then covers just the fix diff; run the two reviewers on it again.
4. **Message a worker only with `tell.sh <slug> "…"`** (or `--file`). Never `hc send` a worker directly: `tell.sh` resolves the worker's Pi terminal and refuses watchers and non-Pi terminals.
5. After a verified slice: add at most one line with `lessons.sh add <slug> "…"`.

## 6. Integrate

Pre-merge gate: verified, reviewed, and `git diff --name-only <base>...worktree/<slug>` inside the brief's `files`. Merge with `git merge --no-ff` into the local base, rerun the full checks on the combined code, and confirm no other lane's work was reverted. Push and deploy: ask, unless the founder has granted a standing `deploy: auto` for this project (record it once with `ledger.sh add decided "deploy: auto for <project> — founder said: <their exact words>"`; scope is merge → release for that project only; a lead never infers or self-grants it). With `deploy: auto`, merge → release runs without asking, and you tell the founder "live at <build/commit>" right after, without being asked; anything else (new infra, prod data/migrations, spend) still needs an ask.

## 7. Ledger and /status

- Ask ONLY for: money or quota beyond the plan, publishing, production changes or deploys, irreversible actions, credentials/access, personal data, founder-only tasks (`only-you`). Everything else: decide, `ledger.sh add decided "…"` with an undo note, move on.
- Show only NEW ledger items, numbered with their ids and the recommended answer, then `Reply like: ok 1 3, park 2, defaults for the rest`; apply the reply with `ledger.sh reply "<their words>"`.
- After a gap or "where are we": `where.sh` (`/status`), not memory. It splits **verified, waiting for merge** from **done, unverified**, shows ages, plan progress, parked fix loops, and suggests `/skill:close-all` for merged and clean workers. `/inbox` = `status.sh --inbox`.
- `where.sh` opens with **Verified, unmerged > N h** (`LEAD_UNMERGED_HOURS`, default 6): merge or park those; do not let verified branches sit.
- `review-pack.sh` runs the brief's check command and puts the result in the pack, so reviewers do not need to run tests. Known pre-existing failures go in the main repo's `.herdr/known-failing.txt`, one `<exact command> :: <regex>` per line; the regex must match the last 30 output lines, so pin the exact failure summary (e.g. `pnpm lint :: ^3 problems`). A matching failure shows as KNOWN-FAILING (baseline) and does not fail verify; any change in the summary does fail. Fix baselines once instead of letting every worker rediscover them.
- Keep `STATUS.md` (from `templates/STATUS.md`) at every merge; compact around 400k tokens (`lead-inbox.ts` sends one hidden warning there; `LEAD_CONTEXT_WARN_TOKENS` overrides); start a fresh lead per phase. A lead never schedules its own periodic wakes or loops: wakes come only from `lead-inbox.ts` events.

## 8. Stop and close

`stop.sh <slug> [--grace S]` interrupts; `close.sh <slug> [--force] [--remove-worktree]` refuses unmerged or dirty work unless `--force`, checks terminal ownership, and keeps the branch (and the folder unless merged + clean with `--remove-worktree`). Before respawning by hand, check whether the branch is already merged.

## 9. Gotchas

- The watcher `lw-<slug>` is a hidden background process (no tab). Typing into it does nothing except raise a `failed` event that tells you to use `tell.sh`.
- Restart watchers after script updates (`close.sh` stops one by PID; `watch.sh <slug>` starts it). Never `pkill`/`killall`; `watch-gc.sh [--kill]` for stale ones.
- `prompt.sh` is a shim for `tell.sh`. hc addresses are base 36 (`t3s`); `hc ls` shows no labels, scripts check ownership with `hc get`.
- Lead restarted? The extension adopts this cwd's workers whose old lead is gone and catches up 30 min; for other workers `watch.sh <slug> --lead $HC_TERMINAL_ID`.
- No recurring polling subagents or `stuck-check.sh` loops; the watcher's stall nudge replaces them.
- Tests: `tests/run.sh` (one-shot, timeouts). Every suite sets `PI_LEAD_TEST=1` and temp state dirs; the libs refuse to write the real `~/.pi/agent/state` in a test run.
- No secrets in briefs or work orders; shared services and ports belong to other projects.

## See also

`templates/` (brief, work order, review prompts, checklist), `/skill:worktree`, `/skill:fsd`, `/skill:close-all`, `docs/agent-stack/HC.md`.

## Founder-facing UI/visual work

- Before briefing a UI feature, restate the exact target element in the founder's words and get a screenshot/URL confirmation (ledger `need`, recommended answer = your reading). A work order's **Target** section carries it.
- Visual or design experiments (sites, themes, art): build ONE hero first and have the founder (or a Sonnet visual review with reference screenshots) accept it before launching a swarm. Set a disk cap for crawls/archives and keep them out of git.
