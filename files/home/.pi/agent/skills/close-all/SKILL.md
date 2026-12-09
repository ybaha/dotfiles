---
name: close-all
description: Close all finished lead workers in one go. Only closes workers whose branch is merged and whose worktree is clean. Use for "close the done worktrees", "close all merged workers", "clean up workers", or `/skill:close-all`.
---

# Close all (merged, clean workers only)

Closes the terminals of this lead's workers that are done. Nothing else: branches and worktree directories are always kept.

## Steps

1. List candidates (read-only):

```bash
~/.pi/agent/skills/close-all/scripts/list-merged.sh
```

It prints two tables: **close** (merged and clean: slug, terminal, merged-into, last commit) and **kept** (with the reason: not merged, dirty, gone, no terminal).

2. Show both tables. Ask the user ONCE: "Close these N workers?" Wait for the answer.
3. On yes, for each slug in the **close** table:

```bash
~/.pi/agent/skills/lead/scripts/close.sh <slug>
```

Never pass `--force`. If `close.sh` refuses, report the slug and the reason and go on to the next.
4. Report: closed, refused, kept. Say that worktrees and branches were retained.

## Rules

- Only the user's confirmed list. Never close a "kept" worker, even if the user says "all"; tell them why and offer `lead` `close.sh --force` as their decision.
- Never delete or move directories or branches.
- Uses the lead state dir (`WORKTREE_WATCHERS_DIR`, default `~/.pi/agent/state/worktree-watchers`). `list-merged.sh --all` includes workers of other leads.
- Nothing to close? Say so in one line.
