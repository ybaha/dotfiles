#!/usr/bin/env bash
set -euo pipefail

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
INSTALL="$ROOT/install.sh"
PASS=0
FAIL=0

assert() {
  local label=$1
  shift
  if "$@"; then
    echo "ok   $label"
    PASS=$((PASS + 1))
  else
    echo "FAIL $label" >&2
    FAIL=$((FAIL + 1))
  fi
}

linux_path() {
  local fake
  fake=$(mktemp -d)
  cat >"$fake/uname" <<'EOF'
#!/usr/bin/env bash
if [[ "${1-}" == -s ]]; then
  echo Linux
else
  command -v /usr/bin/uname >/dev/null && /usr/bin/uname "$@" || /bin/uname "$@"
fi
EOF
  chmod +x "$fake/uname"
  printf '%s' "$fake"
}

assert "install.sh bash syntax" bash -n "$INSTALL"

if command -v zsh >/dev/null 2>&1; then
  assert ".zshrc zsh syntax" zsh -n "$ROOT/files/home/.zshrc"
else
  echo "skip zsh syntax (zsh not installed)"
fi

tmpdir=$(mktemp -d)
fake_uname_dir=$(linux_path)
REAL_HOME="$HOME"
ORIG_PATH="$PATH"
min_path="$fake_uname_dir:/usr/bin:/bin"
trap 'rm -rf "$tmpdir" "$fake_uname_dir"' EXIT

export HOME="$tmpdir/home"
mkdir -p "$HOME"
export PATH="$min_path"

out=$("$INSTALL" --dry-run 2>&1)
assert "dry-run prints link lines" grep -q 'link.*\.zshrc' <<<"$out"
assert "dry-run links local.zsh example" grep -q 'local.zsh.example' <<<"$out"
assert "dry-run no home mutation" test ! -e "$HOME/.zshrc"
assert "dry-run no backup dir" test ! -d "$HOME/.dotfiles-backups"

printf 'legacy\n' >"$HOME/.zshrc"
"$INSTALL" >/dev/null
assert "zshrc is symlink" test -L "$HOME/.zshrc"
assert "backup created" test -n "$(find "$HOME/.dotfiles-backups" -name .zshrc -print -quit 2>/dev/null || true)"

second=$("$INSTALL" 2>&1)
assert "idempotent unchanged zshrc" grep -q 'unchanged.*\.zshrc' <<<"$second"
assert "local.zsh created once" test -f "$HOME/.config/zsh/local.zsh"

pi_home=$(mktemp -d)
mkdir -p "$pi_home"
pi_out=$(env HOME="$pi_home" PATH="$min_path" "$INSTALL" --pi-only 2>&1)
assert "pi-only links AGENTS.md" grep -q 'link.*\.pi/agent/AGENTS.md' <<<"$pi_out"
assert "pi-only links pi-dotfiles-push" grep -q 'pi-dotfiles-push' <<<"$pi_out"
assert "pi-only skips zshrc" test ! -e "$pi_home/.zshrc"
pi_second=$(env HOME="$pi_home" PATH="$min_path" "$INSTALL" --pi-only 2>&1)
assert "pi-only idempotent" grep -q 'unchanged.*AGENTS.md' <<<"$pi_second"

set +e
env HOME="$pi_home" PATH="$min_path" "$INSTALL" --pi-only --packages >/dev/null 2>&1
rc=$?
set -e
assert "pi-only+packages rejected" test "$rc" -eq 2

pi_path="${REAL_HOME}/.local/share/mise/shims:${REAL_HOME}/.local/bin:${ORIG_PATH}"
if env HOME="$REAL_HOME" PATH="$pi_path" node -e "import('$ROOT/tests/pi-test-runtime.mjs').then((m) => m.resolvePiRoot())" >/dev/null 2>&1; then
  assert "pi worktree-lead unit tests" env HOME="$REAL_HOME" PATH="$pi_path" node --test "$ROOT/tests/pi-worktree-lead.test.mjs"
else
  echo "skip pi worktree-lead (Pi runtime not installed)"
fi

assert "lead close state fallback" bash "$ROOT/tests/lead-close-fallback.sh"
assert "pi-dotfiles-push refuses agent failure" bash "$ROOT/tests/pi-dotfiles-push-no-fallback.sh"

chmod +x "$ROOT/files/home/.local/bin/pi-sessions-report" 2>/dev/null || true
assert "pi-sessions-report runs" "$ROOT/files/home/.local/bin/pi-sessions-report" >/dev/null

if [[ "$FAIL" -gt 0 ]]; then
  echo "$PASS passed, $FAIL failed" >&2
  exit 1
fi
echo "$PASS passed, $FAIL failed"
