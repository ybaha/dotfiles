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
# roles.conf maps impl to DeepSeek on OpenCode Go; the Sonnet fallback depends on the live quota
# cache, so pin it off: this suite asserts the role→model map, not the quota.
export LEAD_OC_FALLBACK=0
S="$(cd "$(dirname "${BASH_SOURCE[0]}")/../scripts" && pwd)/spawn.sh"
B="$(mktemp)"; echo brief >"$B"
HB="$(mktemp)"; HCOMPLEX="$(mktemp)"; HBAD="$(mktemp)"
write_header() { # FILE ROLE [EXTRA_HEADER_LINE]
  {
    printf '%s\n' '---' 'slug: dryrun-test' 'base: ""' 'files: [src/**, "docs/a b.md"]' \
      'check: "true"' 'blocked_by: []' 'group: "grp-x"' "role: $2"
    [[ $# -lt 3 ]] || printf '%s\n' "$3"
    printf '%s\n' 'kind: code' '---' 'body'
  } >"$1"
}
write_header "$HB" mech
write_header "$HCOMPLEX" complex
write_header "$HBAD" mech 'file: src/x'
HVIS="$(mktemp)"; HVIS2="$(mktemp)"; HVISHDR="$(mktemp)"; HVISDES="$(mktemp)"
cat >"$HVIS" <<'EOF'
---
slug: dryrun-test
base: ""
files: [src/**]
check: "true"
blocked_by: []
group: ""
role: impl
kind: code
---
Polish the landing page UI and design.
EOF
cat >"$HVIS2" <<'EOF'
---
slug: dryrun-test
base: ""
files: [src/**]
check: "true"
blocked_by: []
group: ""
role: complex
kind: code
---
Polish the landing page UI and design.
EOF
# A visual keyword only in the header (check command) must not warn.
cat >"$HVISHDR" <<'EOF'
---
slug: dryrun-test
base: ""
files: [src/**]
check: "echo polish"
blocked_by: []
group: ""
role: impl
kind: code
---
Fix the parser and add tests.
EOF
# Keywords dropped from the list ("design" alone) must not warn.
cat >"$HVISDES" <<'EOF'
---
slug: dryrun-test
base: ""
files: [src/**]
check: "true"
blocked_by: []
group: ""
role: impl
kind: code
---
Design the new cache layer.
EOF
fail=0
ok() { echo "ok: $1"; }
bad() { echo "FAIL: $1"; fail=1; }
run() { "$S" --slug dryrun-test --brief "$B" --dry-run "$@"; }
run_brief() { local brief="$1"; shift; "$S" --slug dryrun-test --brief "$brief" --dry-run "$@"; }

out="$(run 2>&1)"; rc=$?
[[ $rc == 0 && "$out" == *"model=opencode-go/deepseek-v4.1-flash:medium"* && "$out" == *"role=impl"* ]] && ok "default role" || bad "default: $out"
out="$(run 2>&1)"; [[ "$out" == *"header=none"* ]] && ok "header-less brief prints header=none" || bad "header=none: $out"
out="$(run 2>&1)"; grep -qxF "note: brief has no header; verify will only check commits and a clean tree" <<<"$out" && ok "header-less brief prints the note" || bad "note: $out"
out="$(run --role complex 2>&1)"; [[ "$out" == *"claude-opus-5-5:high"* ]] && ok "complex" || bad "complex: $out"
out="$(run --role mech 2>&1)"; [[ "$out" == *"minimax/MiniMax-M3.1-Flash:medium"* ]] && ok "mech" || bad "mech: $out"
out="$(run --role bogus 2>&1)"; rc=$?; [[ $rc != 0 && "$out" == *"unknown role"* ]] && ok "bogus role fails" || bad "bogus: $out"
out="$(run --model foo/bar 2>&1)"; rc=$?; [[ $rc != 0 && "$out" == *allow-model-override* ]] && ok "model needs flag" || bad "model: $out"
out="$(run --model foo/bar --allow-model-override 2>&1)"; rc=$?; [[ $rc == 0 && "$out" == *WARN* && "$out" == *"model=foo/bar"* ]] && ok "override warns" || bad "override: $out"

# Brief header: validated before anything is created, and it supplies role/group/base.
out="$(run_brief "$HB" 2>&1)"; rc=$?
[[ $rc == 0 && "$out" == *"header=ok"* ]] && ok "valid header" || bad "header ok: $out"
grep -qE '^base_sha=[0-9a-f]{40}$' <<<"$out" && ok "dry-run prints the pinned base sha" || bad "base_sha: $out"
[[ "$out" == *"role=mech"* && "$out" == *"model=minimax/MiniMax-M3.1-Flash:medium"* ]] && ok "header role used when --role is absent" || bad "header role: $out"
[[ "$out" == *"group=grp-x"* ]] && ok "header group used when --group is absent" || bad "header group: $out"
out="$(run_brief "$HB" --role mech 2>&1)"; rc=$?
[[ $rc == 0 && "$out" == *"role=mech"* ]] && ok "matching --role is not a conflict" || bad "matching role: $out"
out="$(run_brief "$HCOMPLEX" --role mech 2>&1)"; rc=$?
[[ $rc != 0 && "$out" == *"conflicts with the brief header role complex; drop one"* ]] && ok "conflicting --role fails" || bad "role conflict: $out"
out="$(run_brief "$HB" --group other 2>&1)"; rc=$?
[[ $rc != 0 && "$out" == *"conflicts with the brief header group grp-x; drop one"* ]] && ok "conflicting --group fails" || bad "group conflict: $out"
out="$(run_brief "$HBAD" 2>&1)"; rc=$?
[[ $rc != 0 ]] && ok "invalid header fails" || bad "invalid header exit: $out"
[[ "$(grep -c '^error: brief header: ' <<<"$out")" == 1 ]] && ok "invalid header prints one error line" || bad "invalid header lines: $out"
[[ "$out" == *"unknown key 'file'"* ]] && ok "invalid header names the key" || bad "invalid header text: $out"
[[ ! -e "$WORKTREE_WATCHERS_DIR/briefs" ]] && ok "dry-run writes no pinned brief" || bad "pinned brief written"

# Visual/UI brief on impl warns once on stderr but still dry-runs; other roles stay quiet.
out="$(run_brief "$HVIS" 2>&1)"; rc=$?
[[ $rc == 0 && "$out" == *"WARN: role impl (DeepSeek) for a visual/UI brief; consider --role complex or --role impl-sonnet"* ]] && ok "impl visual brief warns" || bad "visual warn: $out"
[[ "$(grep -c '^WARN: role impl' <<<"$out")" == 1 ]] && ok "visual warning is one line" || bad "visual warn lines: $out"
out="$(run_brief "$HVIS2" 2>&1)"; rc=$?
[[ $rc == 0 && "$out" != *"WARN: role impl"* ]] && ok "complex visual brief does not warn" || bad "complex visual: $out"
out="$(run_brief "$HVISHDR" 2>&1)"; rc=$?
[[ $rc == 0 && "$out" != *"WARN: role impl"* ]] && ok "visual keyword only in header does not warn" || bad "header visual: $out"
out="$(run_brief "$HVISDES" 2>&1)"; rc=$?
[[ $rc == 0 && "$out" != *"WARN: role impl"* ]] && ok "narrowed keyword list ignores design alone" || bad "design alone: $out"
out="$(run 2>&1)"; rc=$?
[[ $rc == 0 && "$out" != *"WARN: role impl"* ]] && ok "plain brief does not warn" || bad "plain visual: $out"

[[ ! -e "$HOME/.herdr/worktrees/dotfiles/dryrun-test" ]] && ok "no worktree created" || bad "worktree created"
rm -f "$B" "$HB" "$HCOMPLEX" "$HBAD" "$HVIS" "$HVIS2" "$HVISHDR" "$HVISDES"; exit "$fail"
