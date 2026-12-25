# Routing

Before substantial delegation: `bash ~/.pi/agent/extensions/quota-status.sh`; confirm the chosen provider is actually available. Configured defaults may differ by host.

| Role | Model / rule |
|---|---|
| Claude version rule | Default every Claude use to **Opus 5.5 / Sonnet 5.5**: 5.6 acted on its own initiative without permission. **Opus 5.6 is allowed only for 3D work, through the `artist-3d` subagent** (Blender/Godot/three.js models, scenes, materials). Do not put 5.6 in `enabledModels`, `roles.conf`, other agents or job defaults. |
| Planning/review | Shared main-session default is `claude-bridge/claude-sonnet-5-5` / high (`settings.json`). Oracle and `reviewer` pin Opus/high; route routine reviews to `reviewer-sonnet`. |
| Implementation | After plan approval, Cursor Composer 2.5 via `cursor-ide` and the local IDE proxy; never Cursor `agent` CLI or `composer-2.5-fast`. |
| Bounded native work | `scout`/`delegate` (Haiku); MiniMax M3.1 Flash only for mechanical work followed by stronger review. |
| OpenCode Go | `opencode-go/deepseek-v4.1-flash` ("DeepSeek V4.1 Flash 1017"): `scout-oc` for local-only recon (no web access; saves Claude quota) and `worker-oc` for well-specified implementation, always followed by `reviewer-sonnet`/supervisor-run checks. Prefer it for long, cache-heavy runs; prefer Composer `worker` when the task is ambiguous or touches architecture. |
| Delegation | Background by default. Explicitly use `run_in_background: true` for independent work; continue or yield for notifications, not a blocking join. pi-subagents are temporary Pi children, not durable hc terminals. One writer per worktree; compact fresh handoffs and fresh review. |

Never use the direct Anthropic API for Claude. If a service/model is unavailable on this host, ask rather than silently changing billing or execution mode.

### Lead worker roles

`lead/scripts/spawn.sh --role` resolves from `skills/lead/roles.conf`; `--model` needs `--allow-model-override`.

| Role | Model |
|---|---|
| `impl` (default) | `claude-bridge/claude-sonnet-5-5:high` |
| `complex` | `claude-bridge/claude-opus-5-5:high` |
| `review` | `claude-bridge/claude-sonnet-5-5:high` |
| `mech` | `minimax/MiniMax-M3.1-Flash:medium` |
| `oc` | `opencode-go/deepseek-v4.1-flash:high` |

Edits inside a worker still go to the `worker` (Composer) subagent, or `worker-oc` for `oc` workers. Codex is disabled; restore steps are in [PROVIDERS.md](PROVIDERS.md).

Persistent terminals use hc; Ovis/herdr-app grouping is label-based, not old Herdr pane IDs. Chief is disabled pending an hc port. See [HC.md](HC.md) for lifecycle and command mappings.

See [SUBAGENTS.md](SUBAGENTS.md) for configured roles, frontmatter precedence, foreground/background limits, and handoff contracts. A caller's `model` parameter cannot override an agent's pinned model; a different-model opinion needs a reviewed alternative agent definition.
