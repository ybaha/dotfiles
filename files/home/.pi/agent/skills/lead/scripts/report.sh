#!/usr/bin/env bash
# Worker → lead: report.sh done|need|failed|progress "one line" (see --help).
exec python3 "$(dirname "${BASH_SOURCE[0]}")/../lib/report.py" "$@"
