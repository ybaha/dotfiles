#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

SHOW_ALL=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    --all) SHOW_ALL=true; shift ;;
    -h|--help) usage_die "Usage: status.sh [--all]" ;;
    *) usage_die "Usage: status.sh [--all]" ;;
  esac
done

DIR="$(state_dir)"
[[ -d "$DIR" ]] || { echo "no workers"; exit 0; }

shopt -s nullglob
FILES=("$DIR"/*.json)
[[ ${#FILES[@]} -gt 0 ]] || { echo "no workers"; exit 0; }

LEAD_TERMINAL="${HC_TERMINAL_ID:-}"
LEAD_CWD="$PWD"

matches_lead() {
  local f="$1"
  if [[ "$SHOW_ALL" == true ]]; then
    return 0
  fi
  if [[ -n "$LEAD_TERMINAL" ]]; then
    jq -e --arg p "$LEAD_TERMINAL" --arg c "$LEAD_CWD" '.lead.terminal == $p or .lead.cwd == $c' "$f" >/dev/null 2>&1
  else
    jq -e --arg c "$LEAD_CWD" '.lead.cwd == $c' "$f" >/dev/null 2>&1
  fi
}

last_watch_line() {
  local log="$1"
  [[ -f "$log" ]] || { echo "—"; return; }
  local line
  line="$(grep -E 'status=|pane exited' "$log" | tail -1 || true)"
  [[ -n "$line" ]] || { echo "—"; return; }
  if [[ "$line" == *pane\ exited* ]]; then
    if [[ "$line" =~ ^\[([0-9:]+)\] ]]; then
      echo "exited ${BASH_REMATCH[1]}"
    else
      echo "exited"
    fi
    return
  fi
  local status time_part
  status="${line#*status=}"
  status="${status%% *}"
  if [[ "$line" =~ ^\[([0-9:]+)\] ]]; then
    time_part="${BASH_REMATCH[1]}"
  else
    time_part="?"
  fi
  echo "${status} ${time_part}"
}

worker_last_line() {
  local info="$1"
  local last state status_ms now_ms mins max_mins
  last="$(jq -r 'if .state == "finished" then "exited" else (.status.state // "unknown") end' <<<"$info")"
  state="$(jq -r '.status.state // empty' <<<"$info")"
  status_ms="$(jq -r '.status_ms // empty' <<<"$info")"
  if [[ -n "$state" && -n "$status_ms" && "$status_ms" =~ ^[0-9]+$ ]]; then
    now_ms="$(python3 -c 'import time; print(int(time.time()*1000))')"
    mins=$(( (now_ms - status_ms) / 60000 ))
    [[ "$mins" -lt 0 ]] && mins=0
    last="${state} ${mins}m"
    if [[ "$state" == "working" ]]; then
      max_mins="${LEAD_MAX_WORK_MINUTES:-90}"
      if (( mins > max_mins )); then
        last="${state} ${mins}m LONG-RUNNING"
      fi
    fi
  fi
  printf '%s' "$last"
}

printf "%-16s %-32s %5s %5s %6s %s\n" "SLUG" "LAST" "AHEAD" "DIRTY" "MERGED" "WATCHER"
found=0

for f in "${FILES[@]}"; do
  matches_lead "$f" || continue
  found=1
  slug="$(jq -r '.slug' "$f")"
  log="$(jq -r '.logFile // empty' "$f")"
  resolve_state_fields "$f"
  wt="$WT"
  repo="$REPO"
  base="$BASE"

  watch_status="$(watcher_live_status "$slug" 2>/dev/null || echo "—")"
  if [[ -z "$wt" || ! -d "$wt" ]]; then
    printf "%-16s %-32s %5s %5s %6s %s\n" "$slug" "gone" "—" "—" "—" "$watch_status"
    continue
  fi

  ahead="?"
  if git -C "$wt" rev-parse --verify "$base" >/dev/null 2>&1; then
    ahead="$(git -C "$wt" rev-list --count "${base}..HEAD" 2>/dev/null || echo "?")"
  elif [[ -n "$repo" ]] && git -C "$repo" rev-parse --verify "$base" >/dev/null 2>&1; then
    ahead="$(git -C "$wt" rev-list --count "${base}..HEAD" 2>/dev/null || echo "?")"
  fi

  dirty="$(count_dirty_excluding_herdr "$wt")"

  merged="no"
  if [[ -n "$repo" ]] && is_branch_merged_into_base "$repo" "$slug" "$base"; then
    merged="yes"
  fi

  last="unavailable"
  if terminal="$(terminal_for_state "$f" 2>/dev/null || true)" && [[ -n "$terminal" ]] && info="$(hc get "$terminal" 2>/dev/null)"; then
    last="$(worker_last_line "$info")"
  elif [[ -z "$(jq -r '.terminal // empty' "$f")" ]]; then
    last="legacy: $(last_watch_line "$log")"
  fi
  printf "%-16s %-32s %5s %5s %6s %s\n" "$slug" "$last" "$ahead" "$dirty" "$merged" "$watch_status"
done

[[ "$found" -eq 1 ]] || echo "no workers"
