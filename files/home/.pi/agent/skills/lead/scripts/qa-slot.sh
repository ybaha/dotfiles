#!/usr/bin/env bash
# qa-slot.sh [--slots N] [--timeout S] [--name LABEL] -- CMD...
# Runs CMD while holding one of N flock slots (/tmp/qa-slots/slot-<i>.lock).
# qa-slot.sh --status lists current holders.
set -uo pipefail

DIR="${QA_SLOT_DIR:-/tmp/qa-slots}"
SLOTS=4
TIMEOUT=3600
NAME=""
USAGE="Usage: qa-slot.sh [--slots N] [--timeout S] [--name LABEL] -- CMD...   |   qa-slot.sh --status"

die() { echo "$1" >&2; exit 2; }
mkdir -p "$DIR"; chmod 700 "$DIR" 2>/dev/null || true

status() {
  local f held=0 info
  for f in "$DIR"/slot-*.lock; do
    [[ -e "$f" ]] || continue
    info="${f%.lock}.info"
    if flock -n "$f" true 2>/dev/null; then
      echo "$(basename "${f%.lock}"): free"
    else
      held=$((held + 1))
      echo "$(basename "${f%.lock}"): busy $(tr '\n' ' ' <"$info" 2>/dev/null)"
    fi
  done
  [[ $held -gt 0 || -e "$DIR/slot-0.lock" ]] || echo "no slots in use"
  return 0
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --status) status; exit 0 ;;
    --slots) SLOTS="${2:?}"; shift 2 ;;
    --timeout) TIMEOUT="${2:?}"; shift 2 ;;
    --name) NAME="${2:?}"; shift 2 ;;
    -h|--help) echo "$USAGE"; exit 0 ;;
    --) shift; break ;;
    *) die "$USAGE" ;;
  esac
done
[[ $# -gt 0 ]] || die "$USAGE"
[[ "$SLOTS" =~ ^[1-9][0-9]*$ && "$TIMEOUT" =~ ^[1-9][0-9]*$ ]] || die "--slots/--timeout must be positive integers"
NAME="${NAME:-$1}"

# Acquire: poll every slot with a non-blocking lock until one is free.
FD=9
SLOT=""
announced=0
while :; do
  if [[ -n "${LEAD_QA_MAX_LOAD:-}" ]]; then
    load="$(cut -d' ' -f1 /proc/loadavg 2>/dev/null || echo 0)"
    if awk -v l="$load" -v m="$LEAD_QA_MAX_LOAD" 'BEGIN{exit !(l>m)}'; then
      [[ $announced == 1 ]] || { echo "qa-slot: waiting for load < $LEAD_QA_MAX_LOAD (now $load)" >&2; announced=1; }
      sleep 2; continue
    fi
  fi
  for ((i = 0; i < SLOTS; i++)); do
    exec 9>"$DIR/slot-$i.lock"
    if flock -n $FD; then SLOT="$i"; break 2; fi
    exec 9>&-
  done
  [[ $announced == 1 ]] || { echo "qa-slot: waiting for slot ($SLOTS busy; see qa-slot.sh --status)" >&2; announced=1; }
  sleep 0.2
done

INFO="$DIR/slot-$SLOT.info"
trap 'rm -f "$INFO"' EXIT
# Child runs in its own session/process group so the timeout kills only it.
setsid bash -c 'exec 9>&-; exec "$@"' _ "$@" &
CHILD=$!
printf 'label=%s pid=%s start=%s cmd=%s\n' "$NAME" "$CHILD" "$(date +%H:%M:%S)" "$*" >"$INFO"
echo "qa-slot: slot $SLOT acquired ($NAME)" >&2

# 9>&- inside the child above keeps the lock held only by us (released when we exit).
TIMED_OUT="$DIR/.timeout.$$"
rm -f "$TIMED_OUT"
( sleep "$TIMEOUT"; touch "$TIMED_OUT"; kill -TERM -- "-$CHILD" 2>/dev/null; sleep 5; kill -KILL -- "-$CHILD" 2>/dev/null ) 9>&- &
WATCHDOG=$!
trap 'kill -TERM -- "-$CHILD" 2>/dev/null; pkill -P "$WATCHDOG" 2>/dev/null; kill "$WATCHDOG" 2>/dev/null; rm -f "$INFO" "$TIMED_OUT"; exit 130' INT TERM

wait "$CHILD"; RC=$?
pkill -P "$WATCHDOG" 2>/dev/null; kill "$WATCHDOG" 2>/dev/null; wait "$WATCHDOG" 2>/dev/null
if [[ -e "$TIMED_OUT" ]]; then
  rm -f "$TIMED_OUT"
  echo "qa-slot: timed out after ${TIMEOUT}s; killed ${NAME}" >&2
  exit 124
fi
exit "$RC"
