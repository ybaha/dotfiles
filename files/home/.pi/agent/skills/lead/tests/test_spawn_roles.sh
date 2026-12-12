#!/usr/bin/env bash
# Dry-run tests only: no worktree or terminal is created.
set -uo pipefail
# Test isolation: a test must never write the founder's real ~/.pi/agent/state.
LEAD_TEST_TMP="$(mktemp -d)"
trap 'rm -rf "$LEAD_TEST_TMP"' EXIT
export PI_LEAD_TEST=1
export LEAD_VERIFY_AUTO=0
export WORKTREE_WATCHERS_DIR="${WORKTREE_WATCHERS_DIR:-$LEAD_TEST_TMP/worktree-watchers}"
export LEDGER_DIR="${LEDGER_DIR:-$LEAD_TEST_TMP/ledger}"
export LEAD_PLANS_DIR="${LEAD_PLANS_DIR:-$LEAD_TEST_TMP/plans}"
export LEAD_REVIEWS_DIR="${LEAD_REVIEWS_DIR:-$LEAD_TEST_TMP/reviews}"
export LEAD_LESSONS_DIR="${LEAD_LESSONS_DIR:-$LEAD_TEST_TMP/lessons}"
S="$(cd "$(dirname "${BASH_SOURCE[0]}")/../scripts" && pwd)/spawn.sh"
B="$(mktemp)"; echo brief >"$B"
fail=0
ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; fail=1; }
run() { "$S" --slug dryrun-test --brief "$B" --dry-run "$@"; }

out="$(run 2>&1)"; rc=$?
[[ $rc == 0 && "$out" == *"model=claude-bridge/claude-sonnet-5-5:high"* && "$out" == *"role=impl"* ]] && ok "default role" || bad "default: $out"
out="$(run --role complex 2>&1)"; [[ "$out" == *"claude-opus-5-5:high"* ]] && ok "complex" || bad "complex: $out"
out="$(run --role mech 2>&1)"; [[ "$out" == *"minimax/MiniMax-M3.1-Flash:medium"* ]] && ok "mech" || bad "mech: $out"
out="$(run --role bogus 2>&1)"; rc=$?; [[ $rc != 0 && "$out" == *"unknown role"* ]] && ok "bogus role fails" || bad "bogus: $out"
out="$(run --model foo/bar 2>&1)"; rc=$?; [[ $rc != 0 && "$out" == *allow-model-override* ]] && ok "model needs flag" || bad "model: $out"
out="$(run --model foo/bar --allow-model-override 2>&1)"; rc=$?; [[ $rc == 0 && "$out" == *WARN* && "$out" == *"model=foo/bar"* ]] && ok "override warns" || bad "override: $out"
[[ ! -e "$HOME/.herdr/worktrees/dotfiles/dryrun-test" ]] && ok "no worktree created" || bad "worktree created"
rm -f "$B"; exit "$fail"
