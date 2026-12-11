---
name: remind
description: Schedule a reminder or a future agent job (e.g. "in 2 hours"), delivered by desktop notification and Telegram. Recurring unattended agent jobs too. Use for /remind, "remind me in X", "do Y in 2 hours", "check on Z later", "wake me/this agent at 17:00", or recurring daily/weekly checks. Linux only.
---

# Remind

Use the `remind` CLI (systemd user timers; survives reboots, fires late if the machine was off). No sleeping or polling in a session: schedule it and end the turn.

- Reminder for Baha: `remind in 2h "text"` or `remind at 17:30 "text"` (also `tomorrow 09:00`, `2026-12-01 08:00`). Durations need units: `45m`, `2h`, `1h30m`, `1d`.
- Wake an existing agent terminal later (so *you* can follow up): `remind in 2h --to "$HC_TERMINAL_ID" "Check the deploy and report"`. The text is typed into that terminal as a new prompt; Baha is notified too.
- Run an agent later: `remind in 2h --job --cwd /path/to/repo "exact task"`. It starts an interactive `pi` in a new durable hc terminal (`job-<id>`, `--no-parent`) at that time, unattended. The task must be self-contained and scoped (what to do, which files, what not to touch); the job agent is told to call `remind notify "<outcome>"` when done or stuck. Override the agent with `--agent "claude"`. Only schedule jobs Baha asked for, and say plainly in the task if it must not push, deploy or spend money.
- Quota-based times: `bash ~/.pi/agent/skills/remind/scripts/quota-reset.sh minimax|claude-5h|opencode-5h|...` prints the local time just after that window resets, for `remind at`. Run an agent on a specific model with `--agent "pi --model <provider/id>"`. In chat, `/schedule <anything, any time>` does all of this for you.
- `remind ls`, `remind cancel <id|all>`, `remind notify "text"` (send now), `remind status`.
- Confirm back in one line: the id and the local time it fires.

Setup (once, Baha only): `remind token` (hidden prompt), message the bot in Telegram, `remind setup`. Never ask for, print or log the token; it lives in `~/.config/remind/` (0600). Until set up, reminders still show as desktop notifications and `remind` prints a note. If `remind status` shows `hc` missing, `--job` is unavailable.

## Recurring jobs

Job definitions: `~/.pi/agent/jobs/<name>.md` (dotfiles `files/home/.pi/agent/jobs/`). YAML frontmatter (`name`, `schedule` as systemd OnCalendar, `cwd`, plus optional `model`, `timeout`, `enabled`, `notify`, `max_quota_used`); body = the prompt.

1. Write the `.md` file, then `remind job install <name>` (user timers `remind-job-<name>.*`, `Persistent=true`).
2. `remind job ls [--json]` — schedule, state, next run, last result.
3. `remind job run <name> --dry-run` before a real test; `remind job run <name> --now` starts a manual run (uses quota).
4. `remind job pause|resume <name>`, `remind job logs <name> [-n N]`.

Details: `docs/agent-stack/JOBS.md` in dotfiles. To create or change jobs from chat, use `/skill:jobs`.
