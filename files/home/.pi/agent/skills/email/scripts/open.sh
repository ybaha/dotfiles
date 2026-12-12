#!/usr/bin/env bash
# Print the address of the live email chat (label agent=email); start it if none is running.
# The chat is Claude Code with the claude.ai connectors. Reads are pre-allowed; every write
# (send, reply, trash, label, calendar change) still shows a permission prompt for the founder.
set -euo pipefail
NAME="${EMAIL_AGENT_NAME:-email}"  # override only for tests
addr="$(hc ls --json --label "agent=$NAME" 2>/dev/null | jq -r '[.terminals[] | select(.state == "live")][0].address // empty')"
if [[ -n "$addr" ]]; then echo "$addr"; exit 0; fi
DIR="$HOME/.local/state/email-agent"; mkdir -p "$DIR"
source "$(dirname "${BASH_SOURCE[0]}")/tools.sh"
# shellcheck disable=SC2086
hc run --json --bg --no-parent --keep --name "$NAME" --cwd "$DIR" \
  --label "agent=$NAME" --label herdr.space=email --label herdr.tab=email:t1 \
  --label ovis.workspace=email --label ovis.tab=email --label ovis.pane=email \
  claude --model sonnet --permission-mode default --allowedTools $READ_TOOLS 2>/dev/null \
  | jq -r '.address // .terminal.address // empty'
