---
name: ship
description: Merge, check, push and deploy a finished branch, asking before each outward step. Use only when the user explicitly says "ship", "push and deploy", "release" or "test live", or `/skill:ship`.
disable-model-invocation: true
---

# Ship

Take finished work to live. Two hard stops: ask before **push**, ask before **deploy**. Never `--force`. Never print secrets. Never invent a deploy command.

## Repo convention

- `.ship/deploy.sh` and `.ship/verify.sh` in the repo root, or a "Ship" section in the repo docs (README/AGENTS.md) naming the commands.
- Neither exists? Stop and ask the user for the deploy command. Offer to record it in `.ship/`, but do not guess.

## Steps

1. Preflight (read-only): `~/.pi/agent/skills/ship/scripts/preflight.sh [--repo DIR] [--base BRANCH]`. Fix or report anything marked FAIL (dirty tree, remote unreachable). Show the user the summary.
2. Merge: if the work is on a branch not yet in base, `git merge --no-ff <branch>` on base. Conflicts: stop and ask.
3. Check the combined code: the full test/lint/typecheck commands from preflight, then the production build. Any failure: stop and report.
4. **Ask**: "Push <base> to <remote>? (N commits)". Wait. On yes: `git push <remote> <base>` (plain push).
5. **Ask**: "Deploy now?" Wait. On yes: run `.ship/deploy.sh` (or the documented command). Show only the tail of output, never env or tokens.
6. Verify: run `.ship/verify.sh` (or the documented check, e.g. a health URL). Report the result.

## Report

Short, plain English. For each step: **verified / failed / skipped**, with the exact command. End with: what is live, and how to roll back if the repo documents it.

## Rules

- No push, deploy, or production change without an explicit "yes" in this conversation for that step. An earlier "ship it" counts as permission to start, not to skip the questions.
- A failed step stops the flow. Do not retry with `--force` or `--no-verify`.
- If the user says "skip push" or "skip deploy", mark it skipped and continue to verify only what applies.
