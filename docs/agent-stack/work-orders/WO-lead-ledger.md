# Work order: lead ledger + /status catch-up, then quiet inbox

Repo: /home/baha/code/dotfiles (branch worktree/lead-ledger). Owned paths ONLY:
`files/home/.pi/agent/skills/lead/**`, `files/home/.pi/agent/skills/overnight/SKILL.md`,
`files/home/.pi/agent/extensions/lead-inbox.ts`, `files/home/.pi/agent/prompts/**`,
`files/home/.pi/agent/AGENTS.md`, `docs/agent-stack/**`, `tests/**`.
Do NOT touch live terminals, watchers or other repos. Do not reload/restart any lead; the lead does that after merge.
No push. Two commits minimum (Part 1, Part 2). Commit this work order into `docs/agent-stack/work-orders/` first.

## Problem (founder words, summarised)
1. The founder cannot remember what the lead is doing after being away. The OLD `/status` only listed new worker events (inbox) and is empty once read, even when work is waiting on them.
2. Decisions are asked only inside long chat replies and are rebuilt from memory on request. This morning the postmixr lead listed ~25 open items in 5 groups, later +7. Nearly all had a recommended "yes". Nothing is persisted.
3. Worker/watcher messages must never appear in the lead's chat (the chat holds only the founder's messages and the lead's replies). Today the watcher still pushes a digest and a "NEEDS YOU" line with `hc send`, which Pi treats as the founder typing.

## Part 1: ledger + /status catch-up (do this first)

### 1a. `scripts/ledger.sh` (in `files/home/.pi/agent/skills/lead/scripts/`)
Per-project ledger, default dir `~/.pi/agent/state/ledger/` (override `LEDGER_DIR`), project = basename of the git repo root of cwd (override `--project`). Source of truth is machine-readable (JSON or JSONL; your choice), written atomically under flock; a rendered markdown view is generated on demand, not hand-edited. Item ids are numeric, stable, per project, never reused.
Item kinds: `need` (a decision only the founder can make), `only-you` (a task only the founder can do), `decided` (lead decided a reversible thing), `running`, `parked`.
Fields: id, kind, text (one line, plain English), rec (recommended answer, for need), unblocks (what waits on it), revive (condition, for parked), asked_at, status (open|done|undone|answered), answer.
Commands (all print short plain output, exit non-zero on bad input, no secrets ever stored):
- `add KIND "text" [--rec ..] [--unblocks ..] [--revive ..]` prints the new id
- `answer ID [TEXT]` (resolve a need with the founder's answer; default text = its rec), `answer-all-defaults` (takes rec for every open need), `park ID --revive ".."`, `undo ID` (for decided), `done ID`, `reopen ID`
- `ls [--kind K] [--open] [--json]`, `render` (markdown)
- Parsing helper for the lead: `ledger.sh reply "ok 1 3, park 2, defaults for the rest"` applies a founder reply: numbers listed with ok/yes/agree take their rec; `park N`; `no N`/`skip N` marks answered with answer "no"; "defaults/rest/all" takes rec for the remaining open needs. Unknown tokens are reported, nothing applied silently. Print what it applied, one line per item.
Validate text length (<= 300 chars) and strip newlines.

### 1b. `scripts/where.sh`
`where.sh [--project P] [--max-lines 15]`. Merges hard facts with the ledger and prints at most ~15 lines, in this order, empty sections omitted:
1. NEEDS YOU: open `need` and `only-you` items: `#id text (rec: ..)`; plus workers in error/blocked/exited-unexpected state.
2. READY TO SHIP: workers whose report is done and whose branch is not merged (slug, N commits ahead, dirty flag), plus previews up (`previewctl list`, tolerate absence).
3. RUNNING: workers still working, `running` ledger items, scheduled wake-ups/reminders for this project if cheaply discoverable (`remind ls`; tolerate absence).
4. PARKED: `parked` items with revive condition.
5. DECIDED FOR YOU: count + last 3 with `undo #id`.
Hard facts come from the same registry/state `status.sh` uses (reuse its helpers, do not duplicate the logic). If there is nothing at all, print `nothing open`. Never prints secrets. Fast (< 2 s), no network except local commands.
Stale hint: if the newest ledger item is older than the newest worker event, add one line `ledger may be behind the workers, reconcile`.

### 1c. Prompts
- `prompts/status.md` (the founder's command is `/status`; there is NO `/where` command): run `~/.pi/agent/skills/lead/scripts/where.sh` and relay the result in at most 12 short plain lines; do not reconstruct from memory, do not read worker terminals; if the lead KNOWS of an open question or task that is missing from the ledger, add it with `ledger.sh add` first, then relay. This REPLACES the old content of status.md (which ran `status.sh --inbox`).
- `prompts/inbox.md`: the old status.md content (`status.sh --inbox`), for `/inbox`.
- The script may keep the name `where.sh`; user-facing text, prompts, docs, footer hints and AGENTS/lead rules must say `/status` for the catch-up and `/inbox` for raw events. Do not create `prompts/where.md`.

### 1d. Footer (`extensions/lead-inbox.ts`)
Show `N need you · N running · N ready` (omit zeros; keep existing behaviour of counting worker states; add open ledger needs/only-you into "need you"). Read the ledger file read-only with the same bounded-read safety already used. Keep the existing tests green and add one.

### 1e. Rules (short, plain; put the exact text in `skills/lead/SKILL.md` and a 3-line pointer in `~/.pi/agent/AGENTS.md`)
- No decision question goes to the founder without a `ledger.sh add need` line first. In chat show only NEW items, numbered with their ledger ids, each with the recommended answer in brackets, and the line: `Reply like: ok 1 3, park 2, defaults for the rest`. On the founder's reply run `ledger.sh reply "<their words>"`.
- Ask ONLY for: spending money or quota beyond the plan, public statements/publishing, production changes or deploys, irreversible or destructive actions, credentials/access, personal-data decisions, tasks only the founder can do (`only-you`). Everything else: lead decides, records `decided` with a one-line undo, and moves on (matches the global rule "inside a delegated scope decide and document").
- At the start of each lead reply after a long gap, or when asked "where are we", use `where.sh` output, not memory.
- Mark `running` items when an advisor/worker is started and `done` when finished; park with a revive condition instead of dropping.

### 1f. Tests (`tests/test_lead_ledger.py`, plus shell tests if needed; one-shot, wrapped in `timeout`)
Cover: add/ids stable and never reused, answer/default/park/undo/reopen, reply parsing incl. unknown tokens, concurrency (two parallel adds get distinct ids), length/newline validation, render, where.sh ordering + 15 line cap + `nothing open` + stale hint, project key resolution, footer count logic.

## Part 2: quiet inbox (after Part 1 is committed)

Goal: NOTHING from watchers/workers is delivered into the lead's chat by default.
2a. `watch.py`: remove both `hc send` paths to the lead (batched digest and the immediate NEEDS YOU line) unless wake mode is on. Events still append to the inbox files as today.
2b. An `exited` event after that worker already filed a done report is silent (not an event at all, or kind `closed` that never counts as needs-you). Repeated `idle` events for the same slug with the same message collapse into one (update the existing event or skip duplicates); the footer must not double count.
2c. `blocked` and `error` (and unexpected `exited`, which has no done report): send ONE line through the existing `remind` notification path (Telegram/desktop; inspect `remind --help` and `docs/agent-stack/REMIND.md`-style docs for the right call, no new dependency), at most one per worker per 30 minutes, text under 120 chars, no secrets. If no non-interactive notify call exists, log only and say so in the report.
2d. Wake mode: `spawn.sh --wake` (default off) records `wake: true` in the watcher registration; the watcher then keeps the OLD digest + NEEDS YOU `hc send` behaviour for that lead only. Update `skills/overnight/SKILL.md` to pass `--wake` for overnight runs and say why. Add tests for both modes.
2e. Hidden awareness: read `~/.local/share/mise/installs/pi/1.9.0/pi/docs/extensions.md` (before_agent_start, custom_message with `display: false`, context events) in full. Implement in `lead-inbox.ts` a hidden (not displayed, not in the system prompt, to keep the prompt cache intact) note appended at each founder message: at most 3 lines, e.g. `hidden: 2 worker reports unread, 1 needs the founder; run where.sh`. Prove by a unit test or a scratch session that (a) it is not shown in the TUI chat (`display: false`) and (b) the system prompt is unchanged. If Pi cannot do this without displaying it or changing the system prompt, skip 2e and say so in the report; do not hack around it.
2f. Separate read-only feed terminal: `scripts/feed.sh` formats inbox events live (`tail -F` + jq: `HH:MM slug kind message`). `spawn.sh` ensures ONE feed terminal per lead exists (idempotent; check `hc ls` by label first) created with `hc run --bg --no-parent` and labels so it shows as its own Ovis tab next to the lead. Read `hc --skill`, `hc run --help` and `docs/agent-stack/HC.md` first; use only documented flags. The feed terminal must not be mistaken for a worker by status/watch/close-all (give it a distinct label and exclude it in those scripts). Never close or reorganise existing terminals.
2g. Docs: update the lead doc in `docs/agent-stack/` (new section: "Where things show up": footer, /status, /inbox, feed terminal, Telegram for blocked/error, wake mode) and delete stale text that describes the digest/NEEDS-YOU chat lines.

## Not in scope
Do not hide or alter the lead's own background-subagent completion notices (`<task-notification>`): they are how the lead receives subagent results. Do not edit the postmixr repo or its live state. Do not seed the real postmixr ledger (the lead does that after merge). No new global dependencies.

## Verify (all one-shot, wrapped in `timeout`, report each as verified/failed/skipped with the exact command)
1. Existing + new tests: `bash tests/run-tests.sh` (or the repo's documented equivalent; check `AGENTS.md`/README first; no watch mode). Do not start if another run for the same project is active (`pgrep`).
2. Dry run of Part 1 against REAL postmixr worker state with a TEMP ledger: `LEDGER_DIR=$(mktemp -d)`; seed it with the items in `/home/baha/.pi/agent/state/briefs/lead-ledger/seed.tsv` (columns kind|text|rec|unblocks|revive; loop `ledger.sh add`), then run `where.sh --project postmixr` from `/home/baha/code/postmixr` (read-only, do not write anything in that repo) and paste the output into the report. Check it reads well, <= 15 lines, and is accurate versus `hc ls`.
3. Live scratch run (throwaway lead + worker, like the earlier end-to-end test of this stack; clean up only what you started): spawn a worker, let it report done, confirm (a) no `hc send` text reached the lead terminal, (b) the lead's session JSONL contains no user-role message originating from the watcher, (c) footer + `/status` + `/inbox` show the right state, (d) the feed terminal exists once and a second spawn does not create another, (e) a blocked/error event produces exactly one notification and a repeat within 30 min produces none, (f) `--wake` brings the old behaviour back for that lead only.
4. Shell/py hygiene: `bash -n` on every changed script; run `shellcheck` if installed.

## Report (<250 words, plain English)
What changed, the pasted `where.sh` dry-run output, results for items 1-4, anything skipped (e.g. 2c or 2e) with the reason, and decisions you made inside the contract.
