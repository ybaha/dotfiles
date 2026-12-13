---
name: overnight
description: Run unattended work while the user sleeps or is away, then leave a short morning brief. Use for "I'm going to sleep, do everything", "work overnight", "while I'm away", "morning brief", or `/skill:overnight`.
---

# Overnight

The lead runs workers through the night and leaves a plain-English morning brief. Never stall waiting for the user: park decisions, keep working elsewhere.

## 1. Confirm (one batched question)

Ask once, with defaults, then start:

- **Goal:** what must be true by morning?
- **Lanes:** which workers / work orders (or "you pick").
- **Time limit:** e.g. until 07:00. Default: 8 hours.
- **No list:** default is NO push, NO deploy, NO production changes, NO spending (paid APIs, quota top-ups). The user may only widen it in this answer.

If the user already answered some of these, ask only for the rest. Write the answers at the top of the brief file (step 3) before you start.

## 2. Run

- Use `/skill:lead` for workers. No `--wake` needed: the lead chat auto-wakes (hidden message) on need/failed/stalled, group completion and the last worker finishing. Use `--group` per phase and `--next` for the worker that unblocks the next step. Check `/autowake` is on and `LEAD_AUTOWAKE` is not `0`.
- Prefer a plan: `plan.sh add` per lane with `--blocked-by`, then `plan.sh next <plan>` on every wake that says tasks are ready. It never starts a task twice.
- Only verified slices count: `verify.sh` runs on every done. Review each with `review-pack.sh` + the two reviewer prompts, then `fix.sh` for accepted findings (it escalates and parks by itself). Merge verified + reviewed branches into LOCAL base only (unless the user allowed more).
- Message workers only with `tell.sh`; never `hc send` a worker.
- Anything that needs a decision, a credential, a login, money, or something on the "no" list: add one line to the brief's **Needs you** list and continue with other lanes. Do not ask and wait.
- A stuck or failing lane: let `fix.sh` run its rounds; a parked lane goes to **Needs you** and you move on.
- Never print secrets. Never force input through a blocked permission dialog.
- Optional safety net: `remind in <duration> --to "$HC_TERMINAL_ID" "Check overnight lanes"` (see `/skill:remind`) in case the hourly wake cap is hit. Do not poll or sleep.

## 3. Brief

Keep `~/.pi/agent/state/morning-brief-<YYYY-MM-DD>.md` (date of the morning) up to date as you go, from `~/.pi/agent/skills/overnight/morning-brief.template.md`. At the end or at the time limit, finalize it. Short, plain English, exact commands for every "verified" (a slice is verified only with a passing `verify.sh` result). Add one lesson per verified slice with `lessons.sh add`. Sections: Done, Failed or skipped, Blocked, Needs you, Where things are, Next step.

## 4. Notify

When the brief is final, send one line: `remind notify "Morning brief ready: <path> (<N> done, <M> need you)"`. If `remind` is missing or not set up, skip it and say so in the brief.

## Rules

- Every item is **verified / failed / skipped**. No "should work".
- Do not deploy, push, merge outside local base, or spend, even if a worker suggests it.
- Time is up? Stop lanes with `stop.sh`, record their state, write the brief. Do not start new work.
