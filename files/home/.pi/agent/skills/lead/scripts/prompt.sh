#!/usr/bin/env bash
# Compatibility shim for the old prompt.sh usage; tell.sh owns the checks and the send.
# --text goes after `--` so a message that starts with a dash stays text.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ $# -eq 3 && "$2" == --text ]]; then
  set -- "$1" -- "$3"
fi
exec "$SCRIPT_DIR/tell.sh" "$@"
