#!/usr/bin/env bash
# Atomically record worker completion for the lead watcher (authoritative report-ready marker).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

SLUG=""
SHA=""
NOTE=""
USAGE="Usage: report-done.sh --slug S [--sha X] [--note TEXT]"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --slug) SLUG="${2:?}"; shift 2 ;;
    --sha) SHA="${2:?}"; shift 2 ;;
    --note) NOTE="${2:?}"; shift 2 ;;
    -h|--help) usage_die "$USAGE" ;;
    *) usage_die "$USAGE" ;;
  esac
done
[[ -n "$SLUG" ]] || usage_die "$USAGE"
validate_slug "$SLUG"

STATE_FILE="$(state_file_for "$SLUG")"
[[ -f "$STATE_FILE" ]] || { echo "state missing: $STATE_FILE" >&2; exit 2; }
resolve_state_fields "$STATE_FILE"
[[ -n "$WT" && -d "$WT" ]] || { echo "worktree missing: $WT" >&2; exit 2; }

HEAD="${SHA:-$(git -C "$WT" rev-parse HEAD)}"
ahead="0"
if git -C "$WT" rev-parse --verify "$BASE" >/dev/null 2>&1; then
  ahead="$(git -C "$WT" rev-list --count "${BASE}..HEAD" 2>/dev/null || echo 0)"
fi
dirty="$(count_dirty_excluding_herdr "$WT")"

MARKER_DIR="$(state_dir)/done"
if [[ -e "$MARKER_DIR" && -L "$MARKER_DIR" ]]; then
  echo "refuse: symlinked marker directory: $MARKER_DIR" >&2
  exit 2
fi
mkdir -p "$MARKER_DIR"
chmod 700 "$(state_dir)" 2>/dev/null || true

MARKER="${MARKER_DIR}/${SLUG}.json"
if [[ -e "$MARKER" && -L "$MARKER" ]]; then
  echo "refuse: symlinked marker file: $MARKER" >&2
  exit 2
fi

tmp="$(mktemp "${MARKER_DIR}/.${SLUG}.XXXXXX")" || { echo "mktemp failed in $MARKER_DIR" >&2; exit 2; }
jq -n --arg slug "$SLUG" --arg sha "$HEAD" --argjson ahead "$ahead" --argjson dirty "$dirty" \
  --arg note "$NOTE" --arg at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  '{slug:$slug, sha:$sha, ahead:$ahead, dirty:$dirty, note:$note, at:$at}' >"$tmp"
mv "$tmp" "$MARKER"
echo "marker: ${MARKER_DIR}/${SLUG}.json sha=${HEAD} ahead=${ahead} dirty=${dirty}"
summary="report ready: ${ahead} commit(s) ahead, ${dirty} uncommitted"
[[ -z "$NOTE" ]] || summary="${summary}; ${NOTE}"
inbox_append "$SLUG" "done" "$summary" "$HEAD" || echo "warning: inbox event not recorded" >&2
