#!/usr/bin/env bash
# List completion watchers by PID file; optionally stop orphans (never pkill/killall).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

KILL=false
TTL="${LEAD_WATCH_TTL_SEC:-$((12 * 3600))}"
USAGE="Usage: watch-gc.sh [--kill]"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --kill) KILL=true; shift ;;
    -h|--help) usage_die "$USAGE" ;;
    *) usage_die "$USAGE" ;;
  esac
done

PID_DIR="$(state_dir)/watch-pid"

now=$(date +%s)
shopt -s nullglob
found=0
for pf in "$PID_DIR"/*.pid; do
  found=1
  slug="${pf##*/}"; slug="${slug%.pid}"
  flag="ok"
  reason=""
  pid="?"
  if ! (validate_slug "$slug") 2>/dev/null; then
    flag="orphan"; reason="invalid-slug"
  elif [[ -L "$pf" ]]; then
    flag="orphan"; reason="symlink-pid-file"
  elif ! pid="$(read_watcher_pid_file "$slug" 2>/dev/null || true)" || [[ -z "${pid:-}" ]]; then
    flag="orphan"; reason="invalid-pid-file"
    pid="$(head -n1 "$pf" 2>/dev/null || echo ?)"
  elif ! kill -0 "$pid" 2>/dev/null; then
    flag="orphan"; reason="dead-pid"
  elif ! watch_py_cmdline_ok "$pid" "$slug"; then
    flag="orphan"; reason="wrong-cmdline"
  fi

  if [[ "$reason" != invalid-slug ]]; then
    state_file="$(state_file_for "$slug")"
    if [[ ! -f "$state_file" ]]; then
      flag="orphan"; reason="${reason:+$reason,}no-state"
    else
      if ! terminal="$(terminal_for_state "$state_file" 2>/dev/null || true)" || [[ -z "${terminal:-}" ]]; then
        flag="orphan"; reason="${reason:+$reason,}worker-gone"
      elif ! hc get "$terminal" >/dev/null 2>&1; then
        flag="orphan"; reason="${reason:+$reason,}worker-missing"
      fi
    fi
  fi

  mtime=$(stat -c %Y "$pf" 2>/dev/null || echo 0)
  age=$((now - mtime))
  if (( age > TTL )); then
    flag="orphan"; reason="${reason:+$reason,}stale-pid-file"
  fi

  printf '%-16s pid=%-8s %-8s %s\n' "$slug" "$pid" "$flag" "${reason:-live}"

  if [[ "$KILL" == true && "$flag" == orphan ]]; then
    guard_state_write "$pf"
    if [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null && watch_py_cmdline_ok "$pid" "$slug"; then
      kill "$pid" 2>/dev/null || true
    fi
    rm -f "$pf"
    [[ "$reason" == *no-state* ]] && clean_slug_state "$slug"
  fi
done
[[ "$found" -eq 1 ]] || echo "no watcher PID files"

# Inbox files whose worker registration is gone.
INBOX_DIR="$(inbox_dir)"
if [[ -d "$INBOX_DIR" && ! -L "$INBOX_DIR" ]]; then
  for inbox in "$INBOX_DIR"/*.jsonl; do
    [[ -f "$inbox" ]] || continue
    slug="${inbox##*/}"; slug="${slug%.jsonl}"
    (validate_slug "$slug") 2>/dev/null || continue
    [[ -f "$(state_file_for "$slug")" ]] && continue
    printf '%-16s %-8s %s\n' "$slug" orphan "inbox-without-state"
    [[ "$KILL" == true ]] && clean_slug_state "$slug"
  done
fi

# Terminals whose worktree folder is gone.
if [[ "$KILL" == true ]]; then "$SCRIPT_DIR/reap-orphans.sh" --kill; else "$SCRIPT_DIR/reap-orphans.sh"; fi
