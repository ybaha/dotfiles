# Recurring agent jobs (`remind job`)

Clock-driven agent checks without an open Pi session. Systemd user timers call `remind job run <name>`; definitions in `files/home/.pi/agent/jobs/<name>.md` → `~/.pi/agent/jobs/`.

## Add a job

```yaml
---
name: my-check
schedule: *-*-* 08:00:00
cwd: /absolute/path/to/repo
enabled: true
notify: on-action
max_quota_used: 85
---
Self-contained prompt.
```

Optional keys: `model`, `timeout` (CLI defaults apply). Schedules: `*-*-* 07:30:00`, `Mon..Fri *-*-* 08:00`, `hourly`, `*-*-01 09:00`. Then `remind job install <name>` (idempotent; removes timers for deleted, disabled, or paused jobs). Avoid `install --all` without intent.

## Results and commands

Report: `~/.pi/agent/state/job-runs/<name>/<YYYY-MM-DD>.md` (line 1 `Verdict: OK|ACTION NEEDED|FAILED`, findings, P1/P2/P3 + next step). History: `~/.local/share/remind/job-history/<name>.jsonl`. `notify` controls alerts (OK silent under `on-action`); quota skip notifies at most once per day.

`remind job ls [--json]`, `pause|resume <name>`, `logs <name> [-n N]`, `run <name> --dry-run`, `run <name> --now` (manual; ignores enabled/pause). Each run: overlap lock, quota gate, fresh `pi` in hc `job-<name>-<YYYYMMDD>` (`remind=job`, `remind.job=<name>`, `--no-parent`), timeout kills only that terminal, `remind job finish`; finished job terminals older than three days are closed.

## Guardrails

Read-only unless the job says otherwise; no push, deploy, spend money, or secrets in job files. Jobs propose; fixes via `/skill:lead` with the report path. One writer per repo.

## Digest and schedulers

`remind job digest [--notify]` — yesterday's verdict per job. Plain user timer example: `OnCalendar=*-*-* 08:00:00`, `ExecStart=remind job digest --notify`, `Persistent=true`. Pi core has no scheduler; pi-subagents `schedule` and npm schedulers need a live session (`schedulingEnabled:false`). User timers survive reboot and catch up late.

## First job

`postmixr-daily` (`jobs/postmixr-daily.md`, 07:30): `remind job install postmixr-daily` after pull.
