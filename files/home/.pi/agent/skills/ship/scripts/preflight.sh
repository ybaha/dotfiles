#!/usr/bin/env bash
# Read-only preflight for /skill:ship. Network: only `git ls-remote`.
# Usage: preflight.sh [--repo DIR] [--base BRANCH] [--remote NAME]
# Exit 0 if no FAIL lines, 1 otherwise.
set -euo pipefail

REPO="$PWD" BASE="" REMOTE="origin"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo) REPO="${2:?}"; shift 2 ;;
    --base) BASE="${2:?}"; shift 2 ;;
    --remote) REMOTE="${2:?}"; shift 2 ;;
    *) echo "Usage: preflight.sh [--repo DIR] [--base BRANCH] [--remote NAME]" >&2; exit 2 ;;
  esac
done

git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1 || { echo "FAIL not a git repo: $REPO"; exit 1; }
ROOT="$(git -C "$REPO" rev-parse --show-toplevel)"
FAILS=0
ok() { echo "OK   $*"; }
warn() { echo "WARN $*"; }
fail() { echo "FAIL $*"; FAILS=$((FAILS + 1)); }

CUR="$(git -C "$ROOT" symbolic-ref --short HEAD 2>/dev/null || echo "(detached)")"
if [[ -z "$BASE" ]]; then
  BASE="$(git -C "$ROOT" symbolic-ref --short "refs/remotes/$REMOTE/HEAD" 2>/dev/null | sed "s|^$REMOTE/||" || true)"
  if [[ -z "$BASE" ]]; then
    for b in main master; do
      git -C "$ROOT" show-ref --verify --quiet "refs/heads/$b" && { BASE="$b"; break; }
    done
  fi
fi
[[ -n "$BASE" ]] || { fail "cannot determine base branch (use --base)"; exit 1; }
echo "repo=$ROOT branch=$CUR base=$BASE remote=$REMOTE"

# Clean tree
DIRTY="$(git -C "$ROOT" status --porcelain | grep -vE '^.. \.herdr-' | wc -l | tr -d ' ')" || DIRTY=0
if [[ "$DIRTY" -eq 0 ]]; then ok "working tree clean"; else fail "working tree has $DIRTY uncommitted change(s)"; fi

# Merged / ahead state
if ! git -C "$ROOT" rev-parse --verify --quiet "$BASE" >/dev/null; then
  fail "base branch '$BASE' not found"
elif [[ "$CUR" == "$BASE" ]]; then
  ok "on base branch"
elif git -C "$ROOT" merge-base --is-ancestor HEAD "$BASE"; then
  ok "$CUR is already merged into $BASE"
else
  N="$(git -C "$ROOT" rev-list --count "$BASE..HEAD")"
  warn "$CUR is $N commit(s) ahead of $BASE: needs merge (--no-ff)"
fi

# Remote state (the only network call)
if timeout 20 git -C "$ROOT" ls-remote --exit-code "$REMOTE" HEAD >/dev/null 2>&1; then
  ok "remote '$REMOTE' reachable"
  if RH="$(git -C "$ROOT" rev-parse --verify --quiet "refs/remotes/$REMOTE/$BASE")"; then
    AHEAD="$(git -C "$ROOT" rev-list --count "$RH..$BASE" 2>/dev/null || echo "?")"
    BEHIND="$(git -C "$ROOT" rev-list --count "$BASE..$RH" 2>/dev/null || echo "?")"
    echo "INFO $BASE vs $REMOTE/$BASE (last fetch): ahead $AHEAD, behind $BEHIND"
    [[ "$BEHIND" =~ ^[0-9]+$ && "$BEHIND" -gt 0 ]] && warn "$BASE is behind $REMOTE/$BASE: fetch and integrate before pushing"
  else
    warn "no local record of $REMOTE/$BASE (new branch on push?)"
  fi
else
  fail "remote '$REMOTE' not reachable (or not configured)"
fi

# Ship convention
if [[ -x "$ROOT/.ship/deploy.sh" ]]; then ok "deploy: .ship/deploy.sh"
elif [[ -f "$ROOT/.ship/deploy.sh" ]]; then warn "deploy: .ship/deploy.sh exists but is not executable (run with bash)"
elif grep -rqiE '^#+ .*ship' "$ROOT/README.md" "$ROOT/AGENTS.md" "$ROOT/docs" 2>/dev/null; then ok "deploy: a 'Ship' section exists in docs"
else warn "no deploy convention (.ship/deploy.sh or a Ship doc section): ask the user, do not guess"; fi
if [[ -f "$ROOT/.ship/verify.sh" ]]; then ok "verify: .ship/verify.sh"; else warn "no .ship/verify.sh"; fi

# Check/build command discovery (names only, nothing is run)
if [[ -f "$ROOT/package.json" ]] && command -v jq >/dev/null; then
  S="$(jq -r '.scripts // {} | keys[]' "$ROOT/package.json" | grep -E '^(test|lint|typecheck|check|build)' | tr '\n' ' ')"
  echo "INFO package.json scripts: ${S:-none of test/lint/typecheck/check/build}"
fi
[[ -f "$ROOT/Makefile" ]] && echo "INFO Makefile targets: $(grep -oE '^(test|lint|check|build)[a-z-]*:' "$ROOT/Makefile" | tr -d ':' | tr '\n' ' ')"
[[ -f "$ROOT/Cargo.toml" ]] && echo "INFO cargo: cargo test, cargo build --release"
[[ -f "$ROOT/go.mod" ]] && echo "INFO go: go test ./..., go build ./..."
[[ -f "$ROOT/pyproject.toml" ]] && echo "INFO python: pyproject.toml present (look for pytest/ruff config)"

if [[ "$FAILS" -gt 0 ]]; then echo "RESULT $FAILS FAIL"; exit 1; fi
echo "RESULT ok"
