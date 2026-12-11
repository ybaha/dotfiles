#!/usr/bin/env bash
# One-off, READ-ONLY question about the founder's Gmail / Google Calendar (claude.ai connectors).
# All write tools (send, reply, forward, trash, labels, drafts, events) are removed from the session.
# Usage: ask.sh "question" [--model sonnet|haiku]   → prints the answer on stdout.
set -euo pipefail
Q="${1:-}"; [[ -n "$Q" && "$Q" != -h && "$Q" != --help ]] || { sed -n 2,4p "$0" | sed 's/^# //'; exit 2; }
MODEL=sonnet; [[ "${2:-}" == --model ]] && MODEL="${3:?}"
source "$(dirname "${BASH_SOURCE[0]}")/tools.sh"
cd "$HOME"
# shellcheck disable=SC2086  # tool lists are intentionally word-split
ENABLE_CLAUDEAI_MCP_SERVERS=true exec timeout 300 claude -p --model "$MODEL" --permission-mode default \
  --allowedTools $READ_TOOLS ToolSearch --disallowedTools $WRITE_TOOLS Bash Write Edit NotebookEdit WebFetch \
  --append-system-prompt "Read-only email/calendar lookup for an automated agent. Never try to send, reply, change, or delete anything. Answer briefly and factually: who, when, subject, the key lines. Quote IDs only if asked." \
  -- "$Q"
