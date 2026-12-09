# WO-tidy: remove dead weight, trim prompt, hygiene + auth helpers

**Branch:** `worktree/tidy-up` from master @ 9e03795.

## Background & evidence
Audit: four extensions are disabled in settings.json but still ship (herdr-agent-state.ts, herdr-subagent-state/, worktree-lead.ts, worktree-watcher-status.ts); docs still carry struck-through CODEX-DISABLED text; three compaction mechanisms exist (extensions/cheap-compact.ts 344 lines, untracked minimax-compaction.ts, npm pi-idle-compact); the skill list adds ~8.5k chars to every prompt (system prompt sections: preamble 24k, project_context 7k, skills 8.5k chars) and Composer re-sends it uncached on every turn (~2.5B uncached input tokens). The headless box accumulates stale dev servers/chrome (user asked for machine cleanup 3 times; a 20-day-old dev server; a 12-05 RAM spike closed agents; swap clearing needs sudo). The user pasted tokens/OAuth callbacks into chat 4+ times despite the no-credentials rule (gh, Cloudflare, Vercel, Nextcloud, AWS).
Read first: settings.json (read-only), extensions/*, skills/*/SKILL.md frontmatter, docs/agent-stack/*, ~/.pi/agent/state/set-secret.sh and set-aws-setup.sh (examples of the secret pattern; do not print any secret values), files/home/.local/bin/ (conventions).

## Decisions (locked)
1. **Dead extensions:** `git rm` extensions/herdr-agent-state.ts and extensions/herdr-subagent-state/ after grepping that nothing in the repo (scripts, docs, tests, other extensions) imports or references them; if something does, stop and report. Do NOT touch worktree-lead.ts / worktree-watcher-status.ts (lane lead-inbox removes them) or chief-of-staff.*. Do NOT edit settings.json: list the `"-extensions/..."` lines that become obsolete in your report.
2. **Compaction overlap:** read cheap-compact.ts, the pi-idle-compact package (in ~/.pi/agent/npm/ if installed; read-only) and settings; write a ≤25-line finding in your report: what each does, which can be removed, which settings control the threshold (target: compact around 150k tokens). Do not delete cheap-compact.ts or touch minimax-compaction.ts.
3. **Docs cleanup:** remove struck-through / `<!-- CODEX-DISABLED -->` clutter from docs/agent-stack/{PROVIDERS,README,CHIEF,HC,HERDR,CURSOR,PSTACK}.md. Keep a single compact "Restoring Codex" paragraph in PROVIDERS.md. Do NOT edit ROUTING.md or SUBAGENTS.md (lane worker-rules). Do not change meaning of live instructions.
4. **Prompt trimming:** add `disable-model-invocation: true` to skills that are only ever invoked by name: omarchy-app, fable-advisor, restart-pi-agents, create-verification-skill, and any of bug-fix/design-change/review-change that are described as explicit commands in PSTACK.md (verify each in PSTACK.md first). Do NOT change: remind, send-to-phone, preview, artifact, omarchy, lead, worktree, wait-what. For diagnose-crash first find how the desktop notification invokes it; touch it only if it is invoked by name. Report estimated characters removed from the skills section (sum of description lengths before/after).
5. **machine-hygiene tool:** `files/home/.local/bin/machine-hygiene` (bash or python3): read-only by default. Lists stale dev servers (next dev, vite, tsx watch, node servers), chrome/chromium/playwright processes, with PID, age, cwd, owner, flagged "stale" when older than `--older-than` (default 12h) or cwd no longer exists. `--kill PID...` kills only explicitly listed PIDs, after re-checking they are the same user's, older than the threshold, and not an ancestor of itself; never kills by name, never touches hc terminals/pi processes/other users; prints what it did. Also prints memory and swap summary. Write `docs/agent-stack/HYGIENE.md` (≤40 lines): how to use, the text of an optional systemd **user** timer (report only) and a sudoers snippet for passwordless swap clear (`swapoff -a && swapon -a`) for the user to apply themselves. Do NOT install anything, enable timers, or edit sudoers.
6. **headless-auth skill:** `skills/headless-auth/SKILL.md` (≤45 lines) + `scripts/auth-status.sh`: prints OK/MISSING/ERROR per service without ever printing secrets: gh (`gh auth status`), wrangler, vercel, aws (profile list only), nextcloud (`secret-tool lookup` existence check, output discarded), plus a flag for tools that are not installed. SKILL.md rules for agents: never ask the user to paste tokens/OAuth callbacks/codes into chat; prefer API tokens stored via the local keyring or `~/.pi/agent/state/set-secret.sh`-style local files (mode 600, outside repos); describe where each service's credential lives (names/paths only); for a login that truly needs the user, hand over the exact one-line command for the user's own terminal and wait. Not `disable-model-invocation`.
7. **.gitignore / tracked noise:** only report (do not change) whether `files/home/.claude/skills/synced/` should be ignored and how many tracked files it contains.

## Exact files
Edit/remove: the extension files listed, docs listed, SKILL.md frontmatter of the skills listed. Add: files/home/.local/bin/machine-hygiene, docs/agent-stack/HYGIENE.md, skills/headless-auth/**.

## Out of scope
settings.json, ROUTING.md, SUBAGENTS.md, lead skill/scripts, AGENTS.md, worktree-lead.ts, worktree-watcher-status.ts, minimax-compaction.ts, cheap-compact.ts, anything under .claude.

## Verify
- `bash -n`/`python3 -I -m py_compile` + shellcheck if installed.
- machine-hygiene: run it read-only on this box and show output; test `--kill` ONLY against a throwaway `sleep 999` you start yourself (with `--older-than 0`), then confirm it refuses a non-listed PID, a pi/hc process, and a younger process.
- auth-status.sh: run it; confirm no secret value appears in output (grep for token-like strings).
- `git diff --stat` limited to the owned files; frontmatter still parses (each edited SKILL.md has valid YAML between --- lines).

## Done when
All seven items done or explicitly reported; no installs; no secrets in the diff.

## Common constraints (all lanes)
- Repo: `/home/baha/code/dotfiles` (branch `master` @ 9e03795). Live config is symlinked from `files/home/.pi/agent/`. You work ONLY in your own worktree; never edit the base checkout.
- Do NOT edit: `files/home/.pi/agent/settings.json`, `files/home/.pi/agent/skills/send-to-phone/scripts/nc-upload`, `files/home/.pi/agent/extensions/minimax-compaction.ts`, `directory/registry.toml`, `files/home/.claude/**` (uncommitted user work lives on master). If a lane needs a settings.json change, list the exact lines in your report; the lead applies them.
- Other lanes run in parallel; stay inside your owned files (see "Out of scope"). Shared file `lead/SKILL.md` may be edited only in the sections named in your work order.
- Commit in logical steps. Do not push. No secrets in files, prompts or commits.
- Run tests one-shot, wrap anything long in `timeout`, never run servers in the foreground, never stop processes you did not start.
- First commit: copy this work order into `docs/agent-stack/work-orders/` in your worktree.
- Pre-existing facts: `hc` is herdr-core (not old herdr); `$HC_TERMINAL_ID` is a terminal address. Read `hc --skill` before touching hc commands.
- Lead skill paths below are relative to `files/home/.pi/agent/skills/lead/` (call it LEAD/).
