#!/usr/bin/env bash
# Close worker/watcher terminals whose worktree folder no longer exists (e.g. removed by hand with
# `git worktree remove`). Only terminals carrying a dotfiles.worker or dotfiles.watcher label and
# a missing cwd are touched. Default is a dry run.
# Usage: reap-orphans.sh [--kill]
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

KILL=false
case "${1:-}" in
  --kill) KILL=true ;;
  "") ;;
  *) usage_die "Usage: reap-orphans.sh [--kill]" ;;
esac

found=0
while IFS= read -r addr; do
  [[ -n "$addr" ]] || continue
  info="$(hc get "$addr" 2>/dev/null)" || continue
  slug="$(jq -r '.labels["dotfiles.worker"] // .labels["dotfiles.watcher"] // empty' <<<"$info")"
  [[ -n "$slug" ]] || continue
  cwd="$(jq -r '.cwd // empty' <<<"$info")"
  [[ -n "$cwd" && ! -d "$cwd" ]] || continue
  found=$((found + 1))
  printf '%-8s %-20s cwd gone: %s\n' "$addr" "$slug" "$cwd"
  if [[ "$KILL" == true ]]; then
    [[ "$(jq -r '.state' <<<"$info")" == live ]] && hc kill "$addr" >/dev/null 2>&1 || true
    hc rm "$addr" >/dev/null 2>&1 || true
  fi
done < <(hc ls | jq -r '.terminals[] | select(.cwd != null) | .address')

if (( found == 0 )); then echo "no orphan terminals"; elif [[ "$KILL" != true ]]; then echo "${found} orphan terminal(s); run reap-orphans.sh --kill"; fi
