# WO-rules: standing worker rules, qa-slot, roles in spawn.sh, short-output rule

**Branch:** `worktree/worker-rules` from master @ 9e03795.

## Background & evidence
Audit findings: the lead added the same rules by hand after each incident because LEAD/templates/worker-brief.md has none: a foreground `pnpm dev` blocked a worker 9h; a Playwright heredoc hung 6.5h; a careless `pkill` killed another worker's API; workers ended turns with plain text ("You stopped mid-task", ~25 lead nudges); workers claimed visual verification without opening screenshots (~10 rejections, e.g. 84x224 px images); e2e/test runs saturated the box (load ~30, 6-min queued runs, ~80h of e2e + ~47h other tests of blocking bash). Model policy was restated ~12 times ("why composer?", "why opus not sonnet"). The user repeatedly asked for short, simple replies without internal codes, and complained about long status messages.
Read first: LEAD/SKILL.md, LEAD/scripts/spawn.sh, LEAD/lib.sh, LEAD/templates/*, docs/agent-stack/{ROUTING,SUBAGENTS}.md, files/home/.pi/agent/AGENTS.md, files/home/.pi/agent/agents/*.md.

## Decisions (locked)
1. **worker-brief.md** gets a "Standing rules" section: (a) never run a dev server/watcher/long process in the foreground; run it in the background with `timeout`/a log file and stop only what you started; (b) wrap any command that can exceed 2 min in `timeout`; (c) never `pkill`/`killall` by name; kill only PIDs you started; (d) use only the ports from your brief; (e) never end a turn with plain text while work remains: call a tool, run report-done.sh, or ask one concrete question and stop; (f) commit WIP before long/risky steps and before ending; (g) open every screenshot with the read tool, state what is visible and its dimensions before claiming UI done; (h) e2e/Playwright/browser runs only through `qa-slot`; (i) self-review your diff against review-checklist.md before the report; (j) stay inside owned files; no secrets; (k) if one command blocks >10 min, interrupt it and report. Keep it terse (a list, ≤25 lines). Mirror a one-line pointer in work-order.md "How to work".
2. **LEAD/scripts/qa-slot.sh**: `qa-slot.sh [--slots N] [--timeout S] [--name LABEL] -- CMD...` (defaults N=4, S=3600). Slot = `flock` on `/tmp/qa-slots/slot-<i>.lock`; waits (with a visible "waiting for slot" line) until one is free; writes holder info (label, pid, cmd, start) beside the slot; enforces timeout by killing ONLY its own process group; exit code of CMD preserved (124 on timeout). `qa-slot.sh --status` lists holders. Optional load guard via env `LEAD_QA_MAX_LOAD` (off by default).
3. **spawn.sh roles:** add `--role impl|complex|review|mech` (default `impl`) resolved from a single table file `LEAD/roles.conf`: impl → claude-bridge/claude-sonnet-5-5:high, complex → claude-bridge/claude-opus-5-5:high, review → claude-bridge/claude-sonnet-5-5:high, mech → minimax/MiniMax-M3.1-Flash:medium. `--model` is only accepted together with `--allow-model-override` and prints a one-line warning. Add `--dry-run` (prints resolved role/model/worktree path/branch, no side effects) so it is testable. Keep all existing flags, state files and behavior otherwise unchanged. Implementation edits inside the worker still go to the `worker` subagent (Composer) as today.
4. **Global AGENTS.md** (files/home/.pi/agent/AGENTS.md): add a short "Communication" block (≤6 bullets): short plain answers; no internal codes (WO-xx, SHAs, lane names) unless asked; lead with the result; one-line-per-item status; ask all open decisions in one batch and never assume; when resuming a session start with a one-sentence "where we were". Keep the file short.
5. **Lead session hygiene:** add `LEAD/templates/STATUS.md` (Goal, Lanes+owner+state, Locked decisions, Next, Open questions) and in LEAD/SKILL.md add a short subsection "Session hygiene" (put it right after §2) saying: keep STATUS.md updated at every merge; compact around 150k tokens; start a fresh lead for a new phase and read STATUS.md first. Plus edit §3 for `--role` and `--allow-model-override`.
6. Docs: update docs/agent-stack/ROUTING.md and SUBAGENTS.md with the role table; remove the struck-through/CODEX-DISABLED leftovers in these two files only (keep a one-line pointer to PROVIDERS.md for restore steps).

## Exact files
Edit: LEAD/templates/{worker-brief.md,work-order.md}, LEAD/scripts/spawn.sh, LEAD/SKILL.md (**§3 and a new "Session hygiene" subsection only**), files/home/.pi/agent/AGENTS.md, docs/agent-stack/{ROUTING,SUBAGENTS}.md. Add: LEAD/scripts/qa-slot.sh, LEAD/roles.conf, LEAD/templates/STATUS.md, tests under LEAD/tests/ (use a unique file name, e.g. test_spawn_roles.sh and test_qa_slot.sh).

## Out of scope
watch.py/watch.sh/report-done.sh/status.sh/close.sh (lane lead-inbox), skills other than lead, extensions, settings.json, other docs.

## Verify
- `bash -n` all scripts; `shellcheck` if installed.
- qa-slot: 6 `sleep 2` jobs with `--slots 2` take ≈6 s total; timeout test kills the job and returns 124 without touching other processes; `--status` shows holders.
- spawn.sh `--dry-run`: default role resolves to Sonnet high; `--role bogus` fails; `--model X` without override flag fails; with the flag it works and warns. No worktree or terminal is created by these tests.
- Re-read worker-brief.md: ≤25 lines of rules, no contradiction with AGENTS.md.

## Done when
All six decisions implemented, tests pass, diff touches only the owned files, report lists any follow-up the lead must do (e.g. settings.json lines: none expected).

## Common constraints (all lanes)
- Repo: `/home/baha/code/dotfiles` (branch `master` @ 9e03795). Live config is symlinked from `files/home/.pi/agent/`. You work ONLY in your own worktree; never edit the base checkout.
- Do NOT edit: `files/home/.pi/agent/settings.json`, `files/home/.pi/agent/skills/send-to-phone/scripts/nc-upload`, `files/home/.pi/agent/extensions/minimax-compaction.ts`, `directory/registry.toml`, `files/home/.claude/**` (uncommitted user work lives on master). If a lane needs a settings.json change, list the exact lines in your report; the lead applies them.
- Other lanes run in parallel; stay inside your owned files (see "Out of scope"). Shared file `lead/SKILL.md` may be edited only in the sections named in your work order.
- Commit in logical steps. Do not push. No secrets in files, prompts or commits.
- Run tests one-shot, wrap anything long in `timeout`, never run servers in the foreground, never stop processes you did not start.
- First commit: copy this work order into `docs/agent-stack/work-orders/` in your worktree.
- Pre-existing facts: `hc` is herdr-core (not old herdr); `$HC_TERMINAL_ID` is a terminal address. Read `hc --skill` before touching hc commands.
- Lead skill paths below are relative to `files/home/.pi/agent/skills/lead/` (call it LEAD/).
