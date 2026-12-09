#!/usr/bin/env bash
# Read-only: list this lead's workers that are merged and clean (safe to close) and the rest ("kept").
# Usage: list-merged.sh [--all]
# State dir: WORKTREE_WATCHERS_DIR (default ~/.pi/agent/state/worktree-watchers).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LEAD_SCRIPTS="${LEAD_SCRIPTS_DIR:-$SCRIPT_DIR/../../lead/scripts}"
# shellcheck source=/dev/null
source "$LEAD_SCRIPTS/lib.sh"

SHOW_ALL=false
case "${1:-}" in
  "") ;;
  --all) SHOW_ALL=true ;;
  *) usage_die "Usage: list-merged.sh [--all]" ;;
esac

DIR="$(state_dir)"
shopt -s nullglob
FILES=("$DIR"/*.json)
if [[ ${#FILES[@]} -eq 0 ]]; then echo "no workers"; exit 0; fi

LEAD_TERMINAL="${HC_TERMINAL_ID:-}"
mine() {
  [[ "$SHOW_ALL" == true ]] && return 0
  if [[ -n "$LEAD_TERMINAL" ]]; then
    jq -e --arg p "$LEAD_TERMINAL" --arg c "$PWD" '.lead.terminal == $p or .lead.cwd == $c' "$1" >/dev/null 2>&1
  else
    jq -e --arg c "$PWD" '.lead.cwd == $c' "$1" >/dev/null 2>&1
  fi
}

close_rows=""
kept_rows=""
for f in "${FILES[@]}"; do
  mine "$f" || continue
  slug="$(jq -r '.slug' "$f")"
  resolve_state_fields "$f"
  term="$(jq -r '.terminal // "-"' "$f")"
  if [[ -z "$WT" || ! -d "$WT" ]]; then
    kept_rows+="$(printf '%s\t%s\t%s' "$slug" "$term" "worktree gone")"$'\n'; continue
  fi
  if [[ -z "$REPO" ]] || ! branch_worktree_exists "$REPO" "$slug"; then
    kept_rows+="$(printf '%s\t%s\t%s' "$slug" "$term" "branch worktree/$slug missing")"$'\n'; continue
  fi
  if ! is_branch_merged_into_base "$REPO" "$slug" "$BASE"; then
    kept_rows+="$(printf '%s\t%s\t%s' "$slug" "$term" "not merged into $BASE")"$'\n'; continue
  fi
  dirty="$(count_dirty_excluding_herdr "$WT")"
  if [[ "$dirty" -gt 0 ]]; then
    kept_rows+="$(printf '%s\t%s\t%s' "$slug" "$term" "dirty ($dirty uncommitted)")"$'\n'; continue
  fi
  last="$(git -C "$REPO" log -1 --format='%h %s' "worktree/$slug" 2>/dev/null || echo '?')"
  close_rows+="$(printf '%s\t%s\t%s\t%s' "$slug" "$term" "$BASE" "$last")"$'\n'
done

echo "CLOSE (merged, clean)"
if [[ -n "$close_rows" ]]; then
  { printf 'SLUG\tTERMINAL\tMERGED-INTO\tLAST COMMIT\n'; printf '%s' "$close_rows"; } | column -t -s $'\t'
else
  echo "  none"
fi
echo
echo "KEPT"
if [[ -n "$kept_rows" ]]; then
  { printf 'SLUG\tTERMINAL\tREASON\n'; printf '%s' "$kept_rows"; } | column -t -s $'\t'
else
  echo "  none"
fi
