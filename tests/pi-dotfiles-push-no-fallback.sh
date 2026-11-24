#!/usr/bin/env bash
set -euo pipefail

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
PUSH="$ROOT/files/home/.local/bin/pi-dotfiles-push"

scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT

mkdir -p "$scratch/bin" "$scratch/home/.local/state"

# Fake pi always fails (simulates agent timeout/failure).
cat >"$scratch/bin/pi" <<'EOF'
#!/usr/bin/env bash
exit 1
EOF
chmod +x "$scratch/bin/pi"

# Minimal git repo with a local bare remote.
repo="$scratch/repo"
bare="$scratch/remote.git"
git init -b master "$repo" >/dev/null
git init --bare "$bare" >/dev/null
git -C "$repo" remote add origin "$bare"
git -C "$repo" config user.email "test@test"
git -C "$repo" config user.name "test"
printf 'ok\n' >"$repo/README"
git -C "$repo" add README
git -C "$repo" commit -m "init" >/dev/null
git -C "$repo" push -u origin master >/dev/null
printf 'more\n' >>"$repo/README"
git -C "$repo" commit -am "ahead" >/dev/null

before="$(git -C "$bare" rev-parse master)"

set +e
env HOME="$scratch/home" PATH="$scratch/bin:/usr/bin:/bin" \
  PI_DOTFILES_REPO="$repo" PI_DOTFILES_BRANCH=master \
  PI_DOTFILES_PUSH_LOG="$scratch/home/.local/state/pi-dotfiles-push.log" \
  bash "$PUSH" >/dev/null 2>&1
rc=$?
set -e

if [[ "$rc" -eq 0 ]]; then
  echo "expected non-zero exit when pi agent fails" >&2
  exit 1
fi

after="$(git -C "$bare" rev-parse master)"
if [[ "$before" != "$after" ]]; then
  echo "remote advanced despite agent failure" >&2
  exit 1
fi

if ! grep -q 'not pushing' "$scratch/home/.local/state/pi-dotfiles-push.log"; then
  echo "expected refusal log line" >&2
  cat "$scratch/home/.local/state/pi-dotfiles-push.log" >&2
  exit 1
fi

echo "pi-dotfiles-push-no-fallback: ok"
