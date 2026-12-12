#!/usr/bin/env bash
# Start the watcher for one worker: typed inbox events + remind notify; never types into the lead.
# The lead chat wakes itself from the inbox (extensions/lead-inbox.ts auto-wake).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

SLUG=""
LEAD=""
USAGE="Usage: watch.sh SLUG [--lead TERMINAL]"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --lead) LEAD="${2:?}"; shift 2 ;;
    --wake|--no-wake) echo "note: $1 is deprecated and ignored; the lead chat auto-wakes (LEAD_AUTOWAKE, /autowake)" >&2; shift ;;
    -h|--help) usage_die "$USAGE" ;;
    *) [[ -z "$SLUG" ]] || usage_die "$USAGE"; SLUG="$1"; shift ;;
  esac
done
[[ -n "$SLUG" ]] || usage_die "$USAGE"
validate_slug "$SLUG"
STATE_FILE="$(state_file_for "$SLUG")"
[[ -f "$STATE_FILE" ]] || { echo "state missing: $STATE_FILE" >&2; exit 2; }

if [[ -n "$LEAD" ]]; then
  [[ "$LEAD" =~ $LOCAL_TERMINAL_RE ]] || usage_die "refuse non-local lead terminal: $LEAD"
  tmp="${STATE_FILE}.$$"
  jq --arg lead "$LEAD" '.lead.terminal = $lead' "$STATE_FILE" >"$tmp" && mv "$tmp" "$STATE_FILE"
fi
LEAD_TERMINAL="$(jq -r '.lead.terminal // empty' "$STATE_FILE")"
[[ -n "$LEAD_TERMINAL" ]] || { echo "no lead terminal recorded (spawned outside a terminal); run: watch.sh $SLUG --lead <your \$HC_TERMINAL_ID>" >&2; exit 1; }

EXISTING="$(watcher_terminal "$SLUG")" || { echo "hc inventory failed" >&2; exit 1; }
if [[ -n "$EXISTING" ]]; then
  echo "watcher already running: $(watcher_name "$SLUG") ($EXISTING) tells ${LEAD_TERMINAL}"
  exit 0
fi

resolve_state_fields "$STATE_FILE"
mkdir -p "$(state_dir)/done" "$(state_dir)/watch-pid"
PYTHON_BIN="$(command -v python3)"
HC_DIR="$(dirname "$(command -v hc)")"
NAME="$(watcher_name "$SLUG")"
EXTRA_ARGS=()
[[ -n "${LEAD_WATCH_QUIET_SEC:-}" ]] && EXTRA_ARGS+=(--quiet "$LEAD_WATCH_QUIET_SEC")
[[ -n "${LEAD_WATCH_TTL_SEC:-}" ]] && EXTRA_ARGS+=(--ttl "$LEAD_WATCH_TTL_SEC")
ENV_PREFIX=""
for var in LEAD_STALL_MIN LEAD_STALL_POLL_SEC LEAD_NOTIFY_GAP_SEC; do
  if [[ -n "${!var:-}" ]]; then
    [[ "${!var}" =~ ^[0-9]+(\.[0-9]+)?$ ]] || usage_die "$var must be a number"
    ENV_PREFIX+="$var=${!var} "
  fi
done
printf -v LAUNCH '%sPATH=%q:$PATH exec %q %q --slug %q --state %q %s' \
  "$ENV_PREFIX" "$HC_DIR" "$PYTHON_BIN" "$SCRIPT_DIR/watch.py" "$SLUG" "$STATE_FILE" "${EXTRA_ARGS[*]}"
# Own tab in the worker's workspace; removed by hc when the worker's terminal is gone.
OUT="$(hc run --bg --no-parent --rm --name "$NAME" --cwd "$WT" \
  --label "herdr.space=$SLUG" --label "herdr.tab=$SLUG:watch" \
  --label "ovis.workspace=$SLUG" --label "ovis.tab=watch" --label "ovis.pane=$NAME" \
  --label "dotfiles.watcher=$SLUG" "$LAUNCH")"
echo "watcher: $NAME ($(jq -r '.address' <<<"$OUT")) records ${SLUG} events for ${LEAD_TERMINAL}"
ensure_feed "$LEAD_TERMINAL" "$(jq -r '.lead.cwd // empty' "$STATE_FILE")" || true
