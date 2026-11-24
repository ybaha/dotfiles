#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

SLUG=""
GRACE=60

while [[ $# -gt 0 ]]; do
  case "$1" in
    --grace) GRACE="${2:?}"; shift 2 ;;
    -h|--help) usage_die "Usage: stop.sh SLUG [--grace SECONDS]" ;;
    *)
      [[ -z "$SLUG" ]] || usage_die "Usage: stop.sh SLUG [--grace SECONDS]"
      SLUG="$1"
      shift
      ;;
  esac
done

[[ -n "$SLUG" ]] || usage_die "Usage: stop.sh SLUG [--grace SECONDS]"
validate_slug "$SLUG"

STATE_FILE="$(state_file_for "$SLUG")"
[[ -f "$STATE_FILE" ]] || { echo "state missing: $STATE_FILE" >&2; exit 1; }

TERMINAL="$(terminal_for_state "$STATE_FILE")"
INFO="$(hc get "$TERMINAL")"
EXPECTED_CWD="$(jq -r '.worktreePath // empty' "$STATE_FILE")"
if ! jq -e --arg slug "$SLUG" --arg cwd "$EXPECTED_CWD" \
  '.state == "live" and .cwd == $cwd and .labels["dotfiles.worker"] == $slug' <<<"$INFO" >/dev/null; then
  echo "refuse: worker terminal ownership/cwd changed or terminal finished" >&2
  exit 1
fi

hc keys "$TERMINAL" esc   # Pi: escape = app.interrupt; ctrl+c only clears the editor

deadline=$((SECONDS + GRACE))
while (( SECONDS < deadline )); do
  INFO="$(hc get "$TERMINAL")"
  app_state="$(jq -r '.status.state // empty' <<<"$INFO")"
  if [[ "$app_state" == "idle" || "$app_state" == "done" ]]; then
    echo "stop: ${SLUG} is ${app_state}"
    exit 0
  fi
  if [[ "$(jq -r '.state' <<<"$INFO")" != "live" ]]; then
    echo "stop: ${SLUG} terminal finished"
    exit 0
  fi
  sleep 2
done

app_state="$(jq -r '.status.state // working' <<<"$(hc get "$TERMINAL")")"
echo "stop: ${SLUG} still ${app_state} after ${GRACE}s; run: close.sh ${SLUG} (or hc kill ${TERMINAL})" >&2
echo "worktree retained; stop.sh does not kill or remove the worker" >&2
exit 1
