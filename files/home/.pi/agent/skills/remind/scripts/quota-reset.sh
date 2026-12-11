#!/usr/bin/env bash
# Print when a quota window resets, as local "YYYY-MM-DD HH:MM", so it can be fed to `remind at`.
# Usage: quota-reset.sh NAME [--slack MIN]
# NAME: minimax | minimax-week | claude-5h | claude-7d | opencode-5h | opencode-7d | opencode-30d
# Test hook: QUOTA_STATUS_CMD replaces the quota-status.sh call.
set -euo pipefail

USAGE='usage: quota-reset.sh minimax|minimax-week|claude-5h|claude-7d|opencode-5h|opencode-7d|opencode-30d [--slack MIN]'
name="${1:-}"; slack=2
[[ -n "$name" ]] || { echo "$USAGE" >&2; exit 2; }
shift
while [[ $# -gt 0 ]]; do
  case "$1" in
    --slack) slack="${2:?}"; shift 2 ;;
    *) echo "$USAGE" >&2; exit 2 ;;
  esac
done
[[ "$slack" =~ ^[0-9]+$ ]] || { echo "slack must be whole minutes" >&2; exit 2; }

case "$name" in
  minimax)      section="MiniMax"; label="current" ;;
  minimax-week) section="MiniMax"; label="weekly" ;;
  claude-5h)    section="Claude";  label="5h" ;;
  claude-7d)    section="Claude";  label="7d" ;;
  opencode-5h)  section="OpenCode"; label="5h" ;;
  opencode-7d)  section="OpenCode"; label="7d" ;;
  opencode-30d) section="OpenCode"; label="30d" ;;
  *) echo "$USAGE" >&2; exit 2 ;;
esac

if [[ -n "${QUOTA_STATUS_CMD:-}" ]]; then
  # shellcheck disable=SC2086
  out="$($QUOTA_STATUS_CMD 2>/dev/null)" || true
else
  out="$(timeout 60 bash "$HOME/.pi/agent/extensions/quota-status.sh" 2>/dev/null)" || true
fi

ts="$(printf '%s\n' "$out" | awk -v sec="$section" -v lab="$label" '
  /^[^ =]/ { cur = ($0 ~ "^" sec) ? 1 : 0; next }
  cur && $1 == lab ":" {
    if (match($0, /resets [0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}/)) {
      print substr($0, RSTART + 7, 16); exit
    }
  }')"

if [[ -z "$ts" ]]; then
  echo "no reset time found for $name (provider offline or window not reported)" >&2
  exit 1
fi
epoch="$(date -d "$ts" +%s)"
date -d "@$((epoch + slack * 60))" '+%Y-%m-%d %H:%M'
