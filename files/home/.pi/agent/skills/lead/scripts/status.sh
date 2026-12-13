#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

SHOW_ALL=false
INBOX=false
PEEK=false
USAGE="Usage: status.sh [--all] [--inbox [--peek]] | --adopt"
ADOPT=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    --all) SHOW_ALL=true; shift ;;
    --inbox) INBOX=true; shift ;;
    --peek) INBOX=true; PEEK=true; shift ;;
    --adopt) ADOPT=true; shift ;;
    -h|--help) usage_die "$USAGE" ;;
    *) usage_die "$USAGE" ;;
  esac
done

if [[ "$ADOPT" == true ]]; then
  # Lead restarted: take over this cwd's workers whose old lead chat is gone (never from a live lead).
  adopt_workers "${HC_TERMINAL_ID:-}" "$PWD"
  exit 0
fi

DIR="$(state_dir)"
if [[ "$INBOX" == true ]]; then
  empty_msg="no new events"
else
  empty_msg="no workers"
fi
[[ -d "$DIR" ]] || { echo "$empty_msg"; exit 0; }

shopt -s nullglob
FILES=("$DIR"/*.json)
[[ ${#FILES[@]} -gt 0 ]] || { echo "$empty_msg"; exit 0; }

LEAD_TERMINAL="${HC_TERMINAL_ID:-}"
LEAD_CWD="$PWD"

# Print unseen inbox events of this lead's workers (oldest first); advance the cursor unless --peek.
show_inbox() {
  local seen_dir seen_file seen_json f slug inbox seen total printed=0 updates="{}" lines
  seen_dir="$(inbox_seen_dir)"
  seen_file="$seen_dir/$(lead_key).json"
  seen_json="{}"
  [[ -f "$seen_file" && ! -L "$seen_file" ]] && seen_json="$(jq -c 'if type == "object" then . else {} end' "$seen_file" 2>/dev/null || echo '{}')"
  lines=""
  for f in "${FILES[@]}"; do
    matches_lead "$f" || continue
    slug="$(jq -r '.slug // empty' "$f")"
    validate_slug "$slug" 2>/dev/null || continue
    inbox="$(inbox_file "$slug")"
    [[ -f "$inbox" && ! -L "$inbox" ]] || continue
    seen="$(jq -r --arg s "$slug" '.[$s] // 0' <<<"$seen_json")"
    [[ "$seen" =~ ^[0-9]+$ ]] || seen=0
    total="$(wc -l <"$inbox")"
    (( total > seen )) || continue
    lines+="$(tail -n +"$((seen + 1))" "$inbox" | head -n "$((total - seen))" | jq -r '[(.ts | floor | localtime | strftime("%H:%M")), .slug, .kind, ((.summary // .msg // "") + (if .rec then " (rec: " + .rec + ")" else "" end)), (.sha // "" | .[0:7])] | @tsv' 2>/dev/null | awk -F'\t' '{printf "%s %-14s %-8s %s%s\n", $1, $2, $3, $4, ($5 == "" ? "" : " (" $5 ")")}')"$'\n'
    updates="$(jq -c --arg s "$slug" --argjson n "$total" '. + {($s): $n}' <<<"$updates")"
    printed=1
  done
  if [[ "$printed" -eq 0 || -z "${lines//$'\n'/}" ]]; then
    echo "no new events"
  else
    printf '%s' "$lines" | sort -s -k1,1
  fi
  if [[ "$PEEK" != true && "$updates" != "{}" ]]; then
    guard_state_write "$seen_dir" || return 1
    mkdir -p "$seen_dir"
    (
      flock 9
      cur="{}"
      [[ -f "$seen_file" ]] && cur="$(jq -c 'if type == "object" then . else {} end' "$seen_file" 2>/dev/null || echo '{}')"
      jq -c --argjson u "$updates" '. + $u' <<<"$cur" >"$seen_file.$$" && mv "$seen_file.$$" "$seen_file"
    ) 9>"$seen_dir/.lock"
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

if [[ "$INBOX" == true ]]; then
  show_inbox
  exit 0
fi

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

orphans="$("$SCRIPT_DIR/reap-orphans.sh" 2>/dev/null | grep -c 'cwd gone' || true)"
if [[ "${orphans:-0}" -gt 0 ]]; then
  echo "WARNING: ${orphans} terminal(s) point at deleted folders: run reap-orphans.sh --kill"
fi
