# WO-<NNN>: <short title>

**Branch:** `worktree/<slug>`, based on `<base-branch>` @ `<sha if useful>`.

**From:** <link to evidence: issue, audit doc, user report, screenshots>

## Background & evidence

What is wrong or missing today. Cite paths and line ranges. Paste only non-secret excerpts. List what you read to confirm.

## Target (what the founder will see)

The exact element/screen/behaviour, in the founder's words, and how it is confirmed (screenshot, URL, or command). UI work without this section is not ready to brief.

## Decisions (locked)

Bullets the worker must not reopen without asking the lead:

- …

## Exact files and lines

Named paths, symbols, and the change each deliverable requires. Prefer "change X in `path:lines` to Y" over vague areas.

## Out of scope

Explicit non-goals and files owned by another worker or deliverable.

## How to work

- You are the orchestrator in this worktree only.
- Delegate in parallel: `scout-ds-oc` subagents for read-only research/recon, `worker-ds-oc` subagents for edits, each with a self-contained prompt (files, current behaviour, target behaviour, checks) and disjoint files.
- Name files by repo-relative path. Never give the worker an absolute path into the main checkout for a file it must change: it writes in its worktree, and `spawn.sh` adds that worktree path to the brief.
- Review every diff; you commit in logical steps. Do not push.
- Follow the "Standing rules" in the worker brief (background long processes, `qa-slot.sh` for e2e, no name-based kills).

## Verify

Exact commands (unit/integration/lint/build). Which tests to add or extend. Runtime proof if required.

## Constraints

Dependencies, API/response-shape stability, design tokens, no new packages, secrets stay local, etc.

## Local running / ports

How to run app/services; port if this worker shares a machine with others. Record the hc terminal address, not an old Herdr pane ID. Do not stop unrelated terminals/processes or move/delete existing worktree directories.

## Done when

Checklist the lead can verify from git diff, tests, and your report.

## Report format

Under 250 words: commits, files touched, test results, screenshots paths, blockers, anything deferred.
