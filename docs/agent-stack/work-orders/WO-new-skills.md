# WO-skills: ship, close-all and overnight skills

**Branch:** `worktree/new-skills` from master @ 9e03795.

## Background & evidence
Audit of the user's messages: "push / deploy / release / test live" typed ~25 times; "close the done worktrees" ~12; "I'm going to sleep, do everything" 5 times (11-12, 11-24, 11-30, 12-07) with hand-made morning briefs in `~/.pi/agent/state/` (morning-brief-2026-12-08.md, overnight-plan.md, overnight-2026-12-07.md, gameplan-2026-12-01.md). Postmixr has a hand-written deploy script `~/.pi/agent/state/pmx-deploy.sh` (read it as an example only; do not move or edit it). Existing skills to imitate for style and length: LEAD/SKILL.md, worktree/SKILL.md, preview/SKILL.md, remind/SKILL.md. User style preference: very short, plain English. Prod/push/deploy always needs the user's explicit approval (see ~/.pi/agent/AGENTS.md).

## Decisions (locked)
1. **`skills/close-all/`** (user-chosen name). SKILL.md ≤45 lines + `scripts/list-merged.sh` (read-only). It lists this lead's workers (use LEAD/scripts/status.sh --all and the lead state dir; do not re-implement ownership checks) whose `worktree/<slug>` branch is already merged into the base and whose worktree is clean, as a table: slug, terminal, merged-into, last commit. The skill shows the table, asks the user to confirm once, then runs `LEAD/scripts/close.sh <slug>` per slug WITHOUT `--force`. It never deletes or moves directories or branches (close.sh keeps them). Unmerged/dirty ones are listed as "kept" with the reason. Description must say it only closes merged, clean workers.
2. **`skills/ship/`**: SKILL.md ≤60 lines + `scripts/preflight.sh` (read-only checks: clean tree, branch merged/ahead state, CI/test command discovery, remote reachable). Flow: preflight → merge into base with `--no-ff` if needed → full checks + production build → **ask the user before push** → push → **ask before deploy** → run the repo's deploy entry → verify. Repo convention (document it): `.ship/deploy.sh` and `.ship/verify.sh` (or a "Ship" section in the repo's docs); if neither exists, stop and ask what the deploy command is; never invent one. Report verified/failed/skipped with exact commands. Never uses `--force`, never touches prod without approval, never prints secrets.
3. **`skills/overnight/`**: SKILL.md ≤55 lines + `morning-brief.template.md`. Flow: confirm in ONE batched question: goal, which lanes, time limit, hard "no" list (default: no push, no deploy, no prod changes, no spending); the lead then runs workers via /skill:lead; anything needing a decision is written to the brief's "Needs you" list and the work continues elsewhere (never stalls waiting); at the end (or time limit) writes `~/.pi/agent/state/morning-brief-<YYYY-MM-DD>.md` from the template (what finished: verified/failed/skipped; what is blocked; decisions needed; where branches are; next step) in short plain English, and sends a one-line desktop/Telegram note via the existing remind mechanism if `remind` skill supports it (read remind/SKILL.md; do not modify it). Read the existing morning-brief files for the format users liked.
4. Each skill needs correct frontmatter (`name`, trigger-rich one-sentence `description`). Use `disable-model-invocation: true` ONLY for `ship` (it must be invoked explicitly). `close-all` and `overnight` stay model-invocable.
5. Scripts are bash, `set -euo pipefail`, no network calls except `git ls-remote` in preflight, no writes outside the stated paths.

## Exact files
Add only: `files/home/.pi/agent/skills/{close-all,ship,overnight}/**`.

## Out of scope
Everything else (lead scripts, extensions, docs, settings.json, AGENTS.md). Do not edit existing skills; if close-all needs a close.sh change, report it instead.

## Verify
- `bash -n` + `shellcheck` (if installed) on all scripts.
- Build a throwaway git repo in `/tmp/skills-test/` with a bare "remote", a merged branch and an unmerged one; run list-merged.sh against a fake lead state dir (point via env var you add, default to the real one) and show the table is right. Run preflight.sh on the throwaway repo: dirty vs clean cases.
- Frontmatter lints: names match directory names; descriptions ≤300 chars.
- Dry read-through: SKILL.md lines never tell the agent to push/deploy without asking.

## Done when
Three skills present, scripts tested on the throwaway repo, line limits respected, nothing else changed.

## Common constraints (all lanes)
- Repo: `/home/baha/code/dotfiles` (branch `master` @ 9e03795). Live config is symlinked from `files/home/.pi/agent/`. You work ONLY in your own worktree; never edit the base checkout.
- Do NOT edit: `files/home/.pi/agent/settings.json`, `files/home/.pi/agent/skills/send-to-phone/scripts/nc-upload`, `files/home/.pi/agent/extensions/minimax-compaction.ts`, `directory/registry.toml`, `files/home/.claude/**` (uncommitted user work lives on master). If a lane needs a settings.json change, list the exact lines in your report; the lead applies them.
- Other lanes run in parallel; stay inside your owned files (see "Out of scope"). Shared file `lead/SKILL.md` may be edited only in the sections named in your work order.
- Commit in logical steps. Do not push. No secrets in files, prompts or commits.
- Run tests one-shot, wrap anything long in `timeout`, never run servers in the foreground, never stop processes you did not start.
- First commit: copy this work order into `docs/agent-stack/work-orders/` in your worktree.
- Pre-existing facts: `hc` is herdr-core (not old herdr); `$HC_TERMINAL_ID` is a terminal address. Read `hc --skill` before touching hc commands.
- Lead skill paths below are relative to `files/home/.pi/agent/skills/lead/` (call it LEAD/).
