#!/usr/bin/env bash
# Hand a browsing task to Claude in Chrome (the extension in Brave) via Claude Code on the Mac.
# For clicking through UIs; slower and uses Claude quota. Prints Claude's final answer.
# Usage: claude.sh "task" [--model sonnet|haiku|opus]
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
TASK="${1:?usage: claude.sh \"task\" [--model M]}"; MODEL=sonnet; [[ "${2:-}" == --model ]] && MODEL="${3:?}"
RULES="You are driving the founder's real, logged-in browser for an automated agent. Never post, like, follow, reply, send, buy, delete, change settings, or submit forms unless the task explicitly says so; if a step needs that, stop and say so. Work in your own tab group. Finish with a short factual answer."
"${SSH[@]}" "$MAC" "cd /tmp && exec ~/.local/bin/claude -p --chrome --model $(printf %q "$MODEL") --allowedTools mcp__claude-in-chrome ToolSearch --disallowedTools Bash Write Edit NotebookEdit --append-system-prompt $(printf %q "$RULES") -- $(printf %q "$TASK")"
