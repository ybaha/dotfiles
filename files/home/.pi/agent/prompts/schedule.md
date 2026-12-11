Schedule anything for later with `remind` (systemd timers: survive reboots, fire late if the machine was off, no open chat needed). Request: $ARGUMENTS

If the request is empty or says "list": run `remind ls` and `remind job ls`, show them in at most 8 plain lines (id, local time, one-line what), and stop. "cancel <id>" runs `remind cancel <id>`. "change <id> ..." means cancel, then schedule again.

## 1. Work out four things

- **What**: a reminder for Baha, a wake-up for this agent, or a new agent doing a task.
  - Reminder: `remind at|in WHEN "text"`.
  - Wake this chat: add `--to "$HC_TERMINAL_ID"`.
  - New agent: add `--job --cwd DIR [--agent "pi --model ID"]`; it starts an interactive Pi in its own durable terminal `job-<id>`, unattended.
  - Repeats ("every morning", "weekly"): do not use this; use `/skill:jobs`.
- **When**: a duration (`45m`, `2h`, `1h30m`, `1d`), a clock time or date (`17:30`, `tomorrow 09:00`, `2026-12-20 08:00`), or a fuzzy time you must make concrete: "tonight" = 21:00, "morning" = 09:00, "after lunch" = 14:00, "weekend" = Saturday 10:00; a time already past today means tomorrow. Also:
  - **Quota refresh** ("when minimax refreshes", "when my Claude 5h window resets"): `bash ~/.pi/agent/skills/remind/scripts/quota-reset.sh NAME` where NAME is `minimax`, `minimax-week`, `claude-5h`, `claude-7d`, `opencode-5h`, `opencode-7d` or `opencode-30d`. It prints a local time 2 minutes after the reset, ready for `remind at`. If it fails, say so; do not guess.
  - "When worker X finishes" or other events are not timers: say so in one line and offer a time instead.
  - Never sleep, poll or loop in a session to wait.
- **Where** (`--cwd`): the project named in the request under `~/code/<name>` (check it exists); "here" = the current directory; none implied = the current directory. If the task will edit files in a git repo, the task text must tell the agent to first create its own worktree (`/skill:worktree`) and work only there, never in the main checkout.
- **Who runs it** (model): default is the `impl` line in `~/.pi/agent/skills/lead/roles.conf`; `complex`, `review` or `mech` if asked. If the request names a model, check the exact id with `pi --list-models` and use `--agent "pi --model <provider/id>"`. A model that is only the subject of the task (e.g. "benchmark X and Y") is not the runner: put its exact id in the task text.

Ask ONE short batched question only if the what or when is truly unclear, or a named model or project cannot be found. Otherwise decide, and state each default you chose.

## 2. Write a self-contained task (agent jobs only)

The agent starts cold and cannot ask anyone. Put in the task text, in plain words:

- the goal and the exact steps or commands; exact model ids, paths and file names;
- where to write results: `~/.pi/agent/state/scheduled/<short-slug>/result.md`, a short plain summary first, then details;
- limits: no push, merge, deploy, production changes, installs, secrets or spending beyond what the request says; wrap long commands in `timeout`; no `pkill`/`killall`; no polling or scheduling subagents; stop only processes it started;
- if the task burns model quota: first run `bash ~/.pi/agent/extensions/quota-status.sh`; if the needed window is already over 70% used, do nothing except `remind notify` one line saying so;
- last step: `remind notify "<short-slug>: <one-line result>, see <result path>"`.

Never put credentials in the task. Refuse to schedule unattended production writes, deploys or pushes unless the request says so explicitly; if it does, repeat that limit in the task.

## 3. Schedule it and confirm

Run the `remind` command once. Check it with `remind ls`. Reply in at most 3 plain lines: the id, the local time with weekday, and for agents the folder, the model and where the result will be. If `~/.pi/agent/skills/lead/scripts/ledger.sh` exists, also run `ledger.sh add running "scheduled: <what> at <time> (remind <id>)"`.

Examples of requests this handles:

- `/schedule remind me to call the bank tomorrow 10:00`
- `/schedule in 2 hours check the deploy in postmixr and tell me what's wrong` (agent, cwd `~/code/postmixr`)
- `/schedule benchmark minimax m3.1 flash and deepseek from opencode when minimax quota refreshes` (time from `quota-reset.sh minimax`, agent in the repo where the benchmark lives)
- `/schedule wake this chat at 17:00 to review the worker results`
