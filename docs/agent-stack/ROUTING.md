# Routing

Before substantial delegation: `bash ~/.pi/agent/extensions/quota-status.sh`; confirm the chosen provider is actually available. Configured defaults may differ by host.

| Role | Model / rule |
|---|---|
| Planning/review | Shared main-session default is `claude-bridge/claude-sonnet-5-5` / high (`settings.json`). Oracle and `reviewer` pin Opus/high; route routine reviews to `reviewer-sonnet`. <!-- CODEX-DISABLED --> ~~Sol oracle/reviewer (hit usage limits ~50×), Astra for cheaper planning.~~ **[Codex disabled — subscription expired]** |
| Implementation | After plan approval, Cursor Composer 2.5 via `cursor-ide` and the local IDE proxy; never Cursor `agent` CLI or `composer-2.5-fast`. |
| Bounded native work | `scout`/`delegate` (Haiku); MiniMax M3.1 Flash only for mechanical work followed by stronger review. <!-- CODEX-DISABLED --> ~~Luna~~ **[Codex disabled — subscription expired]** |
| Delegation | Background by default. Explicitly use `run_in_background: true` for independent work; continue or yield for notifications, not a blocking join. pi-subagents are temporary Pi children, not durable hc terminals. One writer per worktree; compact fresh handoffs and fresh review. |

Never use the direct Anthropic API for Claude. If a service/model is unavailable on this host, ask rather than silently changing billing or execution mode.

Persistent terminals use hc; Ovis/herdr-app grouping is label-based, not old Herdr pane IDs. Chief is disabled pending an hc port. See [HC.md](HC.md) for lifecycle and command mappings.

See [SUBAGENTS.md](SUBAGENTS.md) for configured roles, frontmatter precedence, foreground/background limits, and handoff contracts. A caller's `model` parameter cannot override an agent's pinned model; a different-model opinion needs a reviewed alternative agent definition.
