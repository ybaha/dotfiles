#!/usr/bin/env bash
# One fix round for a worker: SLUG FINDINGS_FILE [--dry-run] (see --help).
set -euo pipefail
exec python3 "$(dirname "${BASH_SOURCE[0]}")/../lib/fixloop.py" "$@"
