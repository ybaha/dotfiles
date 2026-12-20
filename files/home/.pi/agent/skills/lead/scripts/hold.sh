#!/usr/bin/env bash
# Put a worker on hold so watch.py skips stall episodes and nudges: hold.sh SLUG [on|off] (default on).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

USAGE="Usage: hold.sh SLUG [on|off]"
[[ $# -ge 1 && $# -le 2 ]] || usage_die "$USAGE"
SLUG="$1"
MODE="${2:-on}"
validate_slug "$SLUG"
case "$MODE" in
  on|off) ;;
  *) usage_die "$USAGE" ;;
esac

HOLD_DIR="$(state_dir)/hold"
HOLD_FILE="$HOLD_DIR/$SLUG"
guard_state_write "$HOLD_FILE" || exit 1
if [[ "$MODE" == on ]]; then
  [[ ! -L "$HOLD_FILE" ]] || { echo "refuse: symlinked hold marker: $HOLD_FILE" >&2; exit 1; }
  mkdir -p "$HOLD_DIR"
  printf '%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$HOLD_FILE"
  echo "hold: ${SLUG} on"
else
  rm -f -- "$HOLD_FILE"
  echo "hold: ${SLUG} off"
fi
