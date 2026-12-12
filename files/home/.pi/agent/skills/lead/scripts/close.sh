#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

FORCE=false
REMOVE_WT=false
SLUG=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --force) FORCE=true; shift ;;
    --remove-worktree) REMOVE_WT=true; shift ;;
    -h|--help) usage_die "Usage: close.sh SLUG [--force] [--remove-worktree]" ;;
    *)
      [[ -z "$SLUG" ]] || usage_die "Usage: close.sh SLUG [--force] [--remove-worktree]"
      SLUG="$1"
      shift
      ;;
  esac
done

[[ -n "$SLUG" ]] || usage_die "Usage: close.sh SLUG [--force] [--remove-worktree]"
validate_slug "$SLUG"

STATE_FILE="$(state_file_for "$SLUG")"
if [[ ! -f "$STATE_FILE" ]]; then
  if [[ "$FORCE" == true ]]; then
    echo "state file missing (required without path guess): $STATE_FILE" >&2
  fi
  echo "state file missing: $STATE_FILE" >&2
  # No registration left: still close any terminal labelled for this slug so no stale space remains.
  if [[ "$FORCE" == true ]]; then
    while IFS= read -r addr; do
      [[ -n "$addr" ]] || continue
      hc kill "$addr" >/dev/null 2>&1 || true
      hc rm "$addr" >/dev/null 2>&1 || true
      echo "close: removed leftover terminal ${addr} for ${SLUG}"
    done < <(hc ls | jq -r '.terminals[].address' | while read -r a; do hc get "$a" 2>/dev/null | jq -r --arg s "$SLUG" 'select(.labels["dotfiles.worker"] == $s or .labels["dotfiles.watcher"] == $s) | .address'; done)
    exit 0
  fi
  exit 1
fi

resolve_state_fields "$STATE_FILE"
TERMINAL="$(terminal_for_state "$STATE_FILE")"

if [[ "$FORCE" != true ]]; then
  if ! is_branch_merged_into_base "$REPO" "$SLUG" "$BASE"; then
    echo "refuse: worktree/${SLUG} is not merged into ${BASE} (use --force)" >&2
    exit 1
  fi
  if has_uncommitted_non_herdr "$WT"; then
    echo "refuse: worktree has uncommitted changes (excluding .herdr-*)" >&2
    exit 1
  fi
fi

INFO="$(hc get "$TERMINAL")"
if ! jq -e --arg slug "$SLUG" --arg cwd "$WT" '.cwd == $cwd and .labels["dotfiles.worker"] == $slug' <<<"$INFO" >/dev/null; then
  echo "refuse: terminal ownership/cwd differs from worker state" >&2
  exit 1
fi
# Completion watcher (PID file, never pkill): stops notices during close.
stop_watcher_pid "$SLUG" || true
WATCHER="$(watcher_terminal "$SLUG" || true)"
if [[ -n "$WATCHER" ]]; then
  hc kill "$WATCHER" >/dev/null 2>&1 || true
  hc wait "$WATCHER" --timeout 15 >/dev/null 2>&1 || true
  hc rm "$WATCHER" >/dev/null 2>&1 || true
fi
if [[ "$(jq -r '.state' <<<"$INFO")" == live ]]; then
  hc kill "$TERMINAL" >/dev/null
fi
hc rm "$TERMINAL" >/dev/null
# Resolve this worker's leftover ledger items (running/need) so the ledger stays true.
LEDGER_PROJECT_NAME="$(jq -r '.ledgerProject // empty' "$STATE_FILE")"
[[ -n "$LEDGER_PROJECT_NAME" || -z "$REPO" ]] || LEDGER_PROJECT_NAME="$(basename "$REPO")"
if [[ -n "$LEDGER_PROJECT_NAME" && -f "${LEDGER_DIR:-$HOME/.pi/agent/state/ledger}/${LEDGER_PROJECT_NAME}.json" ]]; then
  "$SCRIPT_DIR/ledger.sh" --project "$LEDGER_PROJECT_NAME" resolve-ref "$SLUG" >/dev/null 2>&1 || true
fi
guard_state_write "$STATE_FILE"
rm -f "$STATE_FILE"
clean_slug_state "$SLUG"
echo "close: ${SLUG} terminal and state removed"
if [[ "$REMOVE_WT" == true ]]; then
  # Folder only, branch always kept. Needs: merged into base and nothing uncommitted except herdr/changelog noise.
  if [[ -d "$WT" ]] && is_branch_merged_into_base "$REPO" "$SLUG" "$BASE" && ! has_uncommitted_non_herdr "$WT" \
     && [[ -z "$(git -C "$WT" status --short | grep -v '^ M .changelog/pending.md$' || true)" ]]; then
    git -C "$REPO" worktree remove --force "$WT" && echo "removed folder: $WT (branch worktree/${SLUG} kept)"
  else
    echo "kept folder: $WT (not merged or has changes)"
  fi
else
  echo "retained: $WT and worktree/${SLUG}; worktree deletion requires separate owner approval (or use --remove-worktree: merged and clean only)"
fi
