#!/usr/bin/env bash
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
Q="$(cd "$(dirname "${BASH_SOURCE[0]}")/../scripts" && pwd)/qa-slot.sh"
export QA_SLOT_DIR="$(mktemp -d)"
fail=0
ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; fail=1; }

# 6 x sleep 2 on 2 slots ~ 6s
start=$SECONDS
for i in 1 2 3 4 5 6; do "$Q" --slots 2 --name "j$i" -- sleep 2 2>/dev/null & done
sleep 1; st="$("$Q" --status)"
wait
el=$((SECONDS - start))
[[ $el -ge 6 && $el -le 8 ]] && ok "throughput ${el}s" || bad "throughput ${el}s (want 6-8)"
[[ "$(grep -c busy <<<"$st")" == 2 ]] && ok "status shows 2 holders" || bad "status: $st"

# exit code preserved
"$Q" -- bash -c 'exit 7' 2>/dev/null; [[ $? == 7 ]] && ok "exit code preserved" || bad "exit code"

# timeout: kills only own group, returns 124
sleep 30 & bystander=$!
start=$SECONDS
"$Q" --timeout 2 -- sleep 30 2>/dev/null; rc=$?
el=$((SECONDS - start))
[[ $rc == 124 && $el -le 4 ]] && ok "timeout 124 in ${el}s" || bad "timeout rc=$rc el=$el"
kill -0 "$bystander" 2>/dev/null && ok "bystander alive" || bad "bystander killed"
kill "$bystander" 2>/dev/null; wait "$bystander" 2>/dev/null

rm -rf "$QA_SLOT_DIR"
exit "$fail"
