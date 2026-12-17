---
slug: <kebab-slug>
base: ""            # filled and pinned by spawn.sh
files: [<glob>, <glob>]   # every path you may change; verify.sh rejects others
check: "<one command that proves it works>"
blocked_by: []
group: ""
role: impl
kind: code          # research = no commits expected
---

## Context (from lead session)

- Repo: `<repo-root>`
- Base branch: `<branch>` @ `<sha>`
- Worktree: `~/.herdr/worktrees/<repo>/<slug>` on `worktree/<slug>`
- hc terminal: `<returned-address>`; visible grouping: `herdr.space=<slug>`, `herdr.tab=<slug>:t1`, `ovis.workspace=<slug>` (not legacy pane IDs)
- Goal: <one sentence>
- Locked decisions: <bullets>
- Related paths: <list>

## Work order

Read and follow:

`<path-to-work-order.md>`

Treat it as the contract. If implementation needs a decision not covered there, ask with `report.sh need` — do not guess.

## Your role

You are the **worker** in this worktree — not the lead. You orchestrate and delegate in parallel: `scout-ds-oc` subagents for read-only research/recon, `worker-ds-oc` subagents for edits, each with a self-contained prompt and disjoint files; start all independent slices at once and keep up to 4 running (queue the rest); do not wait on one helper before launching the next. You integrate, review every diff, run checks yourself, and commit in logical steps. **Do not push.**

Follow `~/.pi/agent/AGENTS.md` and this repo’s `AGENTS.md`. No secrets in prompts or commits.

## Standing rules

- Never run a dev server/watcher/long process in the foreground: background it with `timeout` and a log file; stop only what you started.
- Wrap any command that can exceed 2 min in `timeout`; if one blocks >10 min, interrupt it and report.
- Never `pkill`/`killall` by name; kill only PIDs you started.
- Bug tasks: first run one command that reproduces the failure and paste its output; the fix is done when that command passes.
- Do not spawn your own sub-workers, worktrees or reviewer agents; only the lead does.
- Use only the ports from your brief.
- Never end a turn with plain text while work remains: call a tool or run `report.sh` (below).
- Commit WIP before long/risky steps and before ending.
- Open every screenshot with the read tool; state what is visible and its dimensions before claiming UI done.
- e2e/Playwright/browser runs only through `~/.pi/agent/skills/lead/scripts/qa-slot.sh -- CMD`.
- Review your diff against `templates/review-checklist.md` before the report.
- Stay inside owned files; no secrets.

## Verify before reporting done

Run the work order’s verify section. Capture screenshots if UI changed.

## Report format (<250 words)

```
Implemented: …
Changed files: …
Validation: …
Open risks/questions: …
Recommended next step: …
```

## Tell the lead (last action)

`report.sh done` triggers `verify.sh` automatically: it checks commits ahead, a clean tree, changed files ⊆ `files`, and runs `check`. Run `check` yourself first — a failing verify is reported back as failed.

- `~/.pi/agent/skills/lead/scripts/report.sh done "one-line summary"`
- `~/.pi/agent/skills/lead/scripts/report.sh need "question?" --rec "your answer" [--opt A --opt B] [--only-you]`, then end your turn and wait
- `~/.pi/agent/skills/lead/scripts/report.sh failed "what broke and what you tried"`
- Run exactly one of these as your last action.
