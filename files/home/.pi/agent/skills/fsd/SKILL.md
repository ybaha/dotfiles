---
name: fsd
description: "Build an agreed change end to end: capture \"before\", build in worktrees, independent code review, browser e2e when the UI changed, then one before/after page published with /preview. Use only for /skill:fsd after the user and lead agreed what to build."
disable-model-invocation: true
---

# FSD: from agreed plan to one before/after page

Run in the lead chat after the scope is agreed. You manage; workers write code (`/skill:lead`). Never merge, push or deploy: end with the page and ask. Talk short and plain; no internal codes (WO-xx, SHAs, lane names).

## 0. Plan (short)

Write the agreed scope in 8 lines or fewer: goal, areas, non-goals, how we will know it works, and a numbered list of items (each item = one thing the user will review). Ask ONE batched question for anything missing; never assume product choices. Run `bash ~/.pi/agent/extensions/quota-status.sh`. Read the repo's `AGENTS.md` for test commands, ports, viewports.

## 1. Before

Capture evidence per item BEFORE any edit, from the base branch, into `<run>/before/NN-name.*` (`<run>` = `artifacts/fsd/<slug>/` in the worktree root; add to `.git/info/exclude`):
- UI: Playwright screenshots, same pages/states, viewports 1440x900 and 390x844. Open every image with `read`; note what it shows.
- Not visual: the exact output, query result, or failing test; or a small diagram of the old flow.
- New feature: write "new: no before" and capture the empty state.

## 2. Build

- `/skill:lead`: one worktree worker per item or slice, `spawn.sh --role impl`. Parallel only with disjoint files and distinct ports.
- Brief = plan + before evidence + standing rules. Bugs and P0s get a failing-first test. Workers commit in steps and run the repo checks (via `qa-slot.sh` for heavy runs).
- You do not edit product code.

## 3. Review

Independent `reviewer-sonnet` (high) per `/skill:review-change` on the whole diff vs base; use `reviewer` (Opus) only for security or risky data changes. Each finding: P0/P1/P2, `file:line`, mechanism. Verify before acting. Workers fix P0/P1 with a failing test first; one re-review. Still blocked after round 2: stop and ask.

## 4. Browser e2e (only if UI or a user flow changed; else "skipped: no UI change")

- `~/.pi/agent/skills/lead/scripts/qa-slot.sh -- <cmd>` only; no foreground servers.
- AFTER screenshots: same pages, states, viewports and file names as `before/`. Open every image; state what is visible and its size. A page that differs from the plan is a failure: report it.

## 5. The page (one file, side by side)

Build `<run>/report.html` with `/skill:artifact` rules, then publish with `previewctl` (static, `--save`) and give the link. Offer `/send-to-phone`. Layout:
1. Verdict (READY / NEEDS DECISION / FAILED), 3-line summary, and "not deployed yet".
2. Item by item, in the plan's order: title, one or two plain sentences, then **Before | After** side by side (mobile and desktop pairs). Non-visual items: before/after output or a small diagram.
3. Review: P0/P1 table, fixed or open.
4. Checks: each command verified / failed / skipped.
5. Risks, deferred ideas, decisions needed.
Short words, no jargon. Images are files beside the HTML (relative paths). No secrets, emails or private paths.

## 6. Hand back

Chat: verdict, link, 3 bullets, "merge and ship?". On yes use `/skill:ship`; close workers with `/skill:close-all`.

## Rules

- Nothing is "verified" unless you ran it or opened it.
- A failed step stops the run and goes in the page; at most one retry.
- One writer per worktree; stay inside the agreed scope; extra ideas go to "deferred".
