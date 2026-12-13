#!/usr/bin/env bash
# One-shot test entry point for the lead skill: every python, shell and node suite, no watch mode.
# Usage: tests/run.sh [--quick]   (--quick skips the slow watcher suite test_hc_watch)
set -uo pipefail

export PYTHONDONTWRITEBYTECODE=1

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL="$(cd "$HERE/.." && pwd)"
SCRIPTS="$SKILL/scripts"

# Test isolation: no suite may write the founder's real ~/.pi/agent/state (PI_LEAD_TEST guards it)
# and auto-verify stays off. One temp dir holds every state dir for the whole run.
LEAD_TEST_TMP="$(mktemp -d)"
trap 'rm -rf "$LEAD_TEST_TMP"' EXIT
export PI_LEAD_TEST=1
export LEAD_VERIFY_AUTO=0
export WORKTREE_WATCHERS_DIR="$LEAD_TEST_TMP/worktree-watchers"
export LEDGER_DIR="$LEAD_TEST_TMP/ledger"
export LEAD_PLANS_DIR="$LEAD_TEST_TMP/plans"
export LEAD_REVIEWS_DIR="$LEAD_TEST_TMP/reviews"
export LEAD_LESSONS_DIR="$LEAD_TEST_TMP/lessons"
mkdir -p "$WORKTREE_WATCHERS_DIR" "$LEDGER_DIR" "$LEAD_PLANS_DIR" "$LEAD_REVIEWS_DIR" "$LEAD_LESSONS_DIR"

# The founder's real state dir must be identical before and after the suites. Files that belong to
# a registered live worker are ignored (snapshot_state.py); without a baseline the last suite must
# fail rather than silently compare against nothing.
SNAPSHOT_BEFORE="$LEAD_TEST_TMP/real-state-before"
SNAPSHOT_AFTER="$LEAD_TEST_TMP/real-state-after"
HAVE_BASELINE=false
if python3 "$HERE/snapshot_state.py" "$SNAPSHOT_BEFORE"; then
  HAVE_BASELINE=true
else
  echo "WARN: could not snapshot the real state dir" >&2
fi

# Pre-existing failures on master, reported as "known" only when the failure matches exactly.
# Format: <suite>|<expected failure>. Python suites must end with "(<expected>)" in the
# unittest summary; shell suites must print exactly one "FAIL: " line, starting with <expected>.
# Delete a line when its slice fixes the cause.
KNOWN=(
  "test_hc_watch|failures=15, errors=1"
)

QUICK=false
for arg in "$@"; do
  case "$arg" in
    --quick) QUICK=true ;;
    -h|--help) sed -n '2,3p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "usage: run.sh [--quick]" >&2; exit 2 ;;
  esac
done

OK=0
FAILED=0
KNOWN_N=0
OUT=""
RC=0

# Report the snapshot suite: the one line run.sh prints for the real state dir check.
report_real_state() {
  if [[ "$HAVE_BASELINE" != true ]]; then
    printf 'FAIL real-state untouched (no baseline snapshot)\n'
    FAILED=$((FAILED + 1))
    return
  fi
  if ! python3 "$HERE/snapshot_state.py" "$SNAPSHOT_AFTER"; then
    printf 'FAIL real-state untouched (could not snapshot the real state dir)\n'
    FAILED=$((FAILED + 1))
    return
  fi
  if OUT="$(python3 "$HERE/snapshot_state.py" --compare "$SNAPSHOT_BEFORE" "$SNAPSHOT_AFTER" 2>&1)"; then
    printf 'ok   real-state untouched\n'
    OK=$((OK + 1))
    return
  fi
  printf 'FAIL real-state untouched (a live lead may have written it; re-run to confirm)\n'
  sed 's/^/     /' <<<"$OUT"
  FAILED=$((FAILED + 1))
}

run_in() { # DIR CMD... : capture combined output and exit status of CMD in DIR
  local dir="$1"
  shift
  OUT="$(cd "$dir" && "$@" 2>&1)"
  RC=$?
}

# known_reason SUITE: print the baseline summary when OUT matches it exactly, else nothing.
known_reason() {
  local suite="$1" entry pat
  for entry in "${KNOWN[@]}"; do
    [[ "${entry%%|*}" == "$suite" ]] || continue
    pat="${entry#*|}"
    if [[ "$suite" == *.sh ]]; then
      [[ "$(grep -c '^FAIL: ' <<<"$OUT")" == 1 ]] || return 0
      grep -q "^$pat" <<<"$OUT" || return 0
    else
      grep -qF "($pat)" <<<"$OUT" || return 0
    fi
    printf '%s' "$pat"
    return 0
  done
  return 0
}

report() { # SUITE
  local suite="$1" reason
  reason="$(known_reason "$suite")"
  if [[ -n "$reason" ]]; then
    printf 'known %s (%s)\n' "$suite" "$reason"
    KNOWN_N=$((KNOWN_N + 1))
    return
  fi
  if [[ "$RC" -eq 0 ]]; then
    printf 'ok   %s\n' "$suite"
    OK=$((OK + 1))
    return
  fi
  printf 'FAIL %s\n' "$suite"
  tail -n 30 <<<"$OUT" | sed 's/^/     /'
  FAILED=$((FAILED + 1))
}

# --- python suites: tests/test_*.py, one `unittest` module per file ---
for f in "$HERE"/test_*.py; do
  suite="$(basename "$f" .py)"
  if [[ "$suite" == test_hc_watch && "$QUICK" == true ]]; then
    echo "skip $suite (--quick)"
    continue
  fi
  run_in "$HERE" timeout 300 python3 -m unittest "$suite"
  report "$suite"
done

# --- shell suites: tests/test_*.sh ---
for f in "$HERE"/test_*.sh; do
  suite="$(basename "$f")"
  run_in "$HERE" timeout 120 bash "$f"
  report "$suite"
done

# --- scripts/*.sh parse ---
OUT=""
RC=0
for s in "$SCRIPTS"/*.sh; do
  err="$(bash -n "$s" 2>&1)" || { RC=1; OUT+="${s##*/}: ${err}"$'\n'; }
done
report "bash -n"

# --- node suites stay in the repo checkout (tests/lead-*.test.mjs) ---
ROOT="$(git -C "$SKILL" rev-parse --show-toplevel 2>/dev/null)"
if [[ -z "$ROOT" || ! -f "$ROOT/tests/lead-wake.test.mjs" ]]; then
  echo "skip node (no repo checkout)"
else
  shopt -s nullglob
  node_files=("$ROOT"/tests/lead-*.test.mjs)
  shopt -u nullglob
  run_in "$ROOT" timeout 300 node --test "${node_files[@]}"
  report "node lead-*.test.mjs"
fi

# --- the founder's real state dir must be untouched by every suite above ---
report_real_state

printf '%d ok, %d failed, %d known\n' "$OK" "$FAILED" "$KNOWN_N"
[[ "$FAILED" -eq 0 ]]
