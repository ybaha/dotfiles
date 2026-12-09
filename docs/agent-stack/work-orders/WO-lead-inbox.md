# WO-inbox: quiet lead inbox + stall watchdog + /status

**Branch:** `worktree/lead-inbox` from master @ 9e03795.

## Background & evidence
Audit of 1,445 Pi sessions (Oct 29 – Dec 9). Worker→lead notices (`[lead-watch] ...`, `hc send`) arrive as user-role messages in the lead chat. The human loses their own conversation ("when im talking to the lead of a project, other agents interrupt… i loose the conversation", 11-29; "why was this reporting to you all the time? i closed the watcher bc of it", 11-24). Also ~50 manual "is it stuck?" asks: workers hang on foreground commands (9h, 6.5h incidents) or end turns early, and the watcher only notifies, it never nudges. An ad-hoc detector exists outside the repo: `~/.pi/agent/state/stuck-check.sh` (read it; it checks commit/file age, lock waits).
Read first: LEAD/SKILL.md, LEAD/scripts/{watch.py,watch.sh,report-done.sh,status.sh,lib.sh,close.sh,watch-gc.sh}, extensions/worktree-watcher-status.ts, pi docs `/home/baha/.local/share/mise/installs/pi/1.8.0/pi/docs/extensions.md` (setStatus/widgets/custom messages) and `tui.md` if needed.

## Decisions (locked)
1. Workers never type into the lead chat for routine events. Every event is appended to an inbox (append-only JSONL, atomic append, e.g. `~/.pi/agent/state/worktree-watchers/inbox/<slug>.jsonl`; fields: ts, slug, kind, msg, sha?). Kinds: done, idle, blocked, error, exited, stall, nudged. Per-lead "seen" cursor so unread counts work. Events carry no secrets or worker text beyond a one-line summary.
2. **Immediate (interrupting) events:** `blocked`, `error`, unexpected `exited` → one short line to the lead via the existing `hc send` path: `[lead-watch] <slug> NEEDS YOU: <kind>`.
3. **Batched events:** done, idle, stall, nudged are only recorded. One digest is sent to the lead terminal when: the lead terminal status is idle/done (never while `working`), AND either every lead-owned worker has settled (none `working`) after a ≥30s debounce, or ≥15 min since the last digest (env `LEAD_DIGEST_MIN_GAP_SEC`, default 900). Exactly one sender at a time (flock) so several watcher processes never double-send. Digest ≤3 lines: `[lead-inbox] 3 reports ready (a, b, c); 1 stalled (d). Run: status.sh --inbox`.
4. Check whether Pi extensions can deliver the digest as a compact/collapsible custom message or footer-only instead of a user-role message (docs/extensions.md; `custom_message` entries exist in sessions). If clean and low risk, prefer it; otherwise `hc send`. Document the choice in LEAD/SKILL.md §4.
5. **Footer:** new extension `extensions/lead-inbox.ts` (replaces worktree-watcher-status.ts and the disabled worktree-lead.ts, which you `git rm`) shows `N working · N done · N needs you` in the lead session footer only (match by lead terminal id / cwd, as the old extension scoped by chat). Poll files every 2–5 s; stop on session end; no output when there are no workers.
6. **Stall watchdog inside watch.py** (generalize stuck-check.sh; do not hard-code app dirs: use `git status --porcelain`/commit time and hc status age): a worker is stalled when status=working (or idle/done with dirty tree and no done marker) and no commit/file change for `LEAD_STALL_MIN` min (default 45). Action: record a `stall` event; if the worker terminal is idle/done (turn ended) send ONE nudge via `hc send`: "You look stalled (no file or commit change for N min). Say what you wait on. If a command hangs, interrupt it. Never run servers in the foreground. Commit WIP." Never nudge a terminal that is blocked or working; never force dialogs; at most one nudge per stall episode; log it as `nudged`.
7. `status.sh --inbox`: prints unseen events, one line each, and marks them seen; `--peek` does not mark. Existing `status.sh` and `--all` behavior unchanged.
8. `prompts/status.md` (like `prompts/preview.md`): slash command `/status` that runs `status.sh --inbox` and tells the user the result in ≤8 short plain lines. Check that `/status` does not collide with a built-in Pi command (docs); if it does use `/workers` and say so in your report.
9. Keep the REPORT READY marker semantics: `report-done.sh` still writes the marker AND now appends a `done` inbox event. `watch-gc.sh`/`close.sh` must clean per-slug inbox state safely (no deletion outside state dir).

## Exact files
Edit: LEAD/scripts/{watch.py,watch.sh,report-done.sh,status.sh,lib.sh,close.sh,watch-gc.sh}; LEAD/SKILL.md **only §4 (Wait) and §8 (Gotchas)** plus the script list line at the top. Add: extensions/lead-inbox.ts, prompts/status.md, LEAD/tests/ (python unittest + a fake `hc` shim on PATH). Remove: extensions/worktree-watcher-status.ts, extensions/worktree-lead.ts.

## Out of scope
spawn.sh, templates/*, AGENTS.md, docs/agent-stack/ROUTING.md & SUBAGENTS.md, other skills, settings.json (report the `"-extensions/worktree-lead.ts"` / `"-extensions/worktree-watcher-status.ts"` lines that become obsolete).

## Verify
- `bash -n` on every edited .sh; `shellcheck` if installed.
- `cd LEAD/tests && timeout 120 python3 -m unittest -v`: cover blocked → immediate single line; done+done → one batched digest; lead `working` → digest held; settled workers → digest after debounce; two watchers → one digest; stall → nudge once, never on blocked/working; inbox cursor/--peek; `--inbox` with no events.
- Read-only smoke with the real `hc` (`hc ls`, `hc get`); do not spawn extra visible terminals unless a throwaway scratch run is needed (use `~/.cache/leadtest/`, close it afterwards with close.sh).
- Note: running watchers (`lw-*`) keep old code until restarted; list the restart steps in your report, do not restart other lanes' watchers.

## Done when
Inbox + digest + immediate-blocked behavior proven by tests; footer extension loads (`pi` extension type-checks or load test as the repo does it); `/status` prompt present; stall nudge covered; docs in §4/§8 updated; no routine `hc send` to the lead remains except blocked/error/exited and the digest.

## Common constraints (all lanes)
- Repo: `/home/baha/code/dotfiles` (branch `master` @ 9e03795). Live config is symlinked from `files/home/.pi/agent/`. You work ONLY in your own worktree; never edit the base checkout.
- Do NOT edit: `files/home/.pi/agent/settings.json`, `files/home/.pi/agent/skills/send-to-phone/scripts/nc-upload`, `files/home/.pi/agent/extensions/minimax-compaction.ts`, `directory/registry.toml`, `files/home/.claude/**` (uncommitted user work lives on master). If a lane needs a settings.json change, list the exact lines in your report; the lead applies them.
- Other lanes run in parallel; stay inside your owned files (see "Out of scope"). Shared file `lead/SKILL.md` may be edited only in the sections named in your work order.
- Commit in logical steps. Do not push. No secrets in files, prompts or commits.
- Run tests one-shot, wrap anything long in `timeout`, never run servers in the foreground, never stop processes you did not start.
- First commit: copy this work order into `docs/agent-stack/work-orders/` in your worktree.
- Pre-existing facts: `hc` is herdr-core (not old herdr); `$HC_TERMINAL_ID` is a terminal address. Read `hc --skill` before touching hc commands.
- Lead skill paths below are relative to `files/home/.pi/agent/skills/lead/` (call it LEAD/).
