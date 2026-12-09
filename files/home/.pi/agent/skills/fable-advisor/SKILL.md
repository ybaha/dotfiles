---
name: fable-advisor
description: Get a plan from the latest Fable in its own worktree, then have the latest Sonnet implement it in a second worktree. Use for /skill:fable-advisor <goal> or "ask Fable how to build X, then build it".
disable-model-invocation: true
---

# Fable advisor, Sonnet builder

Needs `hc`, `git`, `jq`, `pi`. Spawn mechanics: `~/.pi/agent/skills/lead/scripts/{spawn.sh,prompt.sh}` (read `hc --skill` and the `lead` skill first). Claude only via `claude-bridge`.

**Never assume. Ask me for every decision the goal leaves open, in one batch**: base branch, scope, constraints, off-limits files, plus each question Fable raises. Don't answer on my behalf.

1. Latest models (re-resolve each run):
   `m() { pi --list-models | awk -v f="claude-$1-" '$1=="claude-bridge" && index($2,f)==1 {print $2}' | sort -V | tail -1; }`
   Run `bash ~/.pi/agent/extensions/quota-status.sh`; if either model is missing or out of quota, ask me.
2. Advisor: write `~/.pi/agent/state/advice/<slug>/brief.md` (goal, repo, base SHA, my answers, and **your lead terminal address**—the literal value of `$HC_TERMINAL_ID` in this session, not a variable for the child). Tell Fable: read-only, no repo edits; ask me through you with `hc send <that address>`; write the plan to `.../plan.md` (steps, files, decisions with alternatives, risks, verification, open questions) and report. Spawn `spawn.sh --slug adv-<slug> --brief <brief> --model claude-bridge/$(m fable):high` (slug ≤12 chars). Fable/Sonnet implementation here is an intentional exception to the Composer-for-implementation default.
3. Relay between Fable and me via `prompt.sh adv-<slug>`. Don't poll; `hc wait` or yield.
4. Show me the plan summary and its open questions. **Wait for my approval.**
5. Builder: write `.../impl-brief.md` making `plan.md` the contract (stop and report on anything it doesn't cover; no push). Spawn `impl-<slug>` with `claude-bridge/$(m sonnet):medium` from the same base.
6. Report slugs, branches, terminals, paths. Fable stays up for review via `prompt.sh adv-<slug>`. Ask before merge, push or closing anything.
