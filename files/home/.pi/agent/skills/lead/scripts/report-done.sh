#!/usr/bin/env bash
# Deprecated shim for old briefs: report-done.sh --slug S [--sha X] [--note TEXT] → report.sh done.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SLUG=""
SHA=""
NOTE=""
USAGE="Usage: report-done.sh --slug S [--sha X] [--note TEXT]  (prefer: report.sh done \"summary\")"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --slug) SLUG="${2:?}"; shift 2 ;;
    --sha) SHA="${2:?}"; shift 2 ;;
    --note) NOTE="${2:?}"; shift 2 ;;
    *) echo "$USAGE" >&2; exit 2 ;;
  esac
done
[[ -n "$SLUG" ]] || { echo "$USAGE" >&2; exit 2; }
# One line, at most 200 characters (not bytes), so old long notes still report.
NOTE="$(printf '%s' "${NOTE:-report ready}" | python3 -c 'import sys; print(" ".join(sys.stdin.read().split())[:200])')"
args=(done "$NOTE" --slug "$SLUG")
[[ -z "$SHA" ]] || args+=(--sha "$SHA")
exec "$SCRIPT_DIR/report.sh" "${args[@]}"
