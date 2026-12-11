#!/usr/bin/env bash
# Read-only live view of inbox events for one lead's workers.
set -euo pipefail

FEED_PID=$$

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

LEAD=""
: "${FEED_POLL_SEC:=5}"
: "${FEED_LEAD_CHECK_SEC:=30}"
USAGE='Usage: feed.sh --lead TERMINAL'

while [[ $# -gt 0 ]]; do
  case "$1" in
    --lead) LEAD="${2:?}"; shift 2 ;;
    -h|--help) usage_die "$USAGE" ;;
    *) usage_die "$USAGE" ;;
  esac
done

[[ -n "$LEAD" ]] || usage_die "$USAGE"
[[ "$LEAD" =~ $LOCAL_TERMINAL_RE ]] || usage_die "refuse non-local lead terminal: $LEAD"
[[ "$FEED_POLL_SEC" =~ ^[0-9]+$ ]] || usage_die "FEED_POLL_SEC must be an integer"
[[ "$FEED_LEAD_CHECK_SEC" =~ ^[0-9]+$ ]] || usage_die "FEED_LEAD_CHECK_SEC must be an integer"

command -v hc jq tail >/dev/null || usage_die "missing dependency: hc, jq, or tail"

# v1 events carry .summary (and .rec for need); legacy lines carry .msg.
JQLINE='(.ts | floor | localtime | strftime("%H:%M")) + " " + .slug + " " + .kind + " " + (.summary // .msg // "") + (if .rec then " (rec: " + .rec + ")" else "" end)'
JQFMT="fromjson? | select(type == \"object\" and .slug?) | ${JQLINE}"

declare -A FOLLOWED=()
declare -a PIPE_PIDS=()
LAST_LEAD_CHECK=0

kill_tree() {
  local pid="$1" child
  [[ "$pid" =~ ^[0-9]+$ ]] || return 0
  while IFS= read -r child; do
    [[ -n "$child" ]] && kill_tree "$child"
  done < <(pgrep -P "$pid" 2>/dev/null || true)
  kill "$pid" 2>/dev/null || true
}

cleanup() {
  local pid
  for pid in "${PIPE_PIDS[@]:-}"; do
    kill_tree "$pid"
  done
}
trap cleanup EXIT INT TERM

inbox_ok() {
  local inbox="$1" dir
  dir="$(inbox_dir)"
  [[ ! -L "$dir" && ! -L "$inbox" ]] || {
    echo "refuse: symlinked inbox path: $inbox" >&2
    return 1
  }
  [[ -f "$inbox" ]] || return 1
  return 0
}

collect_slugs() {
  local dir f slug
  dir="$(state_dir)"
  shopt -s nullglob
  for f in "$dir"/*.json; do
    [[ -f "$f" && ! -L "$f" ]] || continue
    jq -e --arg p "$LEAD" '.lead.terminal == $p' "$f" >/dev/null 2>&1 || continue
    slug="$(jq -r '.slug // empty' "$f")"
    validate_slug "$slug" 2>/dev/null || continue
    printf '%s\n' "$slug"
  done
}

start_follow() {
  local inbox="$1" tail_n="$2"
  (
    tail -q -F --pid="$FEED_PID" -n "$tail_n" "$inbox" 2>/dev/null | jq --unbuffered -R -r "$JQFMT"
  ) &
  PIPE_PIDS+=("$!")
}

lead_still_live() {
  local info
  info="$(hc get "$LEAD" 2>/dev/null)" || return 1
  jq -e '.state == "live"' <<<"$info" >/dev/null
}

print_recent_history() {
  local slug inbox dir tmp
  dir="$(state_dir)"
  tmp="$(mktemp)"
  while IFS= read -r slug || [[ -n "$slug" ]]; do
    [[ -z "$slug" ]] && continue
    inbox="$(inbox_file "$slug")"
    inbox_ok "$inbox" || continue
    cat "$inbox" >>"$tmp" 2>/dev/null || true
  done < <(collect_slugs)
  if [[ -s "$tmp" ]]; then
    jq -r -R -s '[split("\n")[] | select(length > 0) | fromjson? | select(type == "object")] | sort_by(.ts) | .[-10:][] | '"$JQLINE" "$tmp"
  fi
  rm -f "$tmp"
}

echo "feed for lead $LEAD"

mapfile -t INITIAL_SLUGS < <(collect_slugs)
for slug in "${INITIAL_SLUGS[@]:-}"; do
  inbox="$(inbox_file "$slug")"
  if inbox_ok "$inbox"; then
    FOLLOWED["$slug"]=1
    start_follow "$inbox" 0
  fi
done

print_recent_history

while true; do
  now="$(date +%s)"
  if (( now - LAST_LEAD_CHECK >= FEED_LEAD_CHECK_SEC )); then
    if ! lead_still_live; then
      exit 0
    fi
    LAST_LEAD_CHECK=$now
  fi

  while IFS= read -r slug || [[ -n "$slug" ]]; do
    [[ -z "$slug" ]] && continue
    [[ -n "${FOLLOWED[$slug]:-}" ]] && continue
    inbox="$(inbox_file "$slug")"
    inbox_ok "$inbox" || continue
    FOLLOWED["$slug"]=1
    start_follow "$inbox" +1
  done < <(collect_slugs)

  sleep "$FEED_POLL_SEC"
done
