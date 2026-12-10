---
name: jobs
description: Create, schedule, list, pause or run recurring unattended agent jobs (daily/weekly checks, "run X every morning", "check Y every day at 8", list/pause/resume/run jobs, show the latest job report). Use for /jobs and any request to schedule a recurring agent job.
---

# Jobs (recurring agent runs)

Jobs are `~/.pi/agent/jobs/<name>.md` files (symlinked from dotfiles — commit there). Systemd timers via `remind job install <name>`. See `docs/agent-stack/JOBS.md`.

## Create from a user request

1. Pick `name` (stem rules, max 19 chars). Defaults: read-only posture, `notify: on-action`, `timeout: 45m`, default model, `max_quota_used: 85`. No push/deploy/spend unless the user explicitly allows it.
2. Ask **one batched question** only for missing schedule, `cwd`, notify preference, or time limit.
3. Write the file: frontmatter + a **self-contained** body — allowed reads and how (read-only commands), aggregates not personal data, proposals only (P1/P2/P3 + exact next step). (The report path and `remind job finish` step are added automatically by the run preamble.)
4. Tell the user the path must be committed in dotfiles.

## Install and test

- `remind job install <name>` — never `install --all` without asking.
- `remind job run <name> --now --dry-run` first; `--now` only if the user agrees (real agent, uses quota; skipped when quota is above `max_quota_used`).

## Operate

`remind job ls`, `pause|resume <name>`, `logs <name>`, `run <name> --now`. Newest report: `ls -t ~/.pi/agent/state/job-runs/<name>/ | head -1` — summarise verdict, date, gist, proposed actions.

## Fix findings

Jobs never apply fixes. For "fix P1" (or similar), hand the specific proposed action to `/skill:lead` with the report path; do not edit product code in the job terminal.

No secrets in job files. Mention the quota gate when scheduling heavy runs.
