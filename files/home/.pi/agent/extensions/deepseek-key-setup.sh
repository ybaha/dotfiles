#!/usr/bin/env bash
# Store the direct DeepSeek API key for Pi (DeepSeek V4.1 Flash on api.deepseek.com).
# The key is read from a hidden prompt, never echoed, and saved to
# ~/.config/pi/deepseek.key with mode 0600. It is then verified with one
# balance call and a one-shot chat completion.
set -uo pipefail

KEY_FILE="${HOME}/.config/pi/deepseek.key"
mkdir -p "$(dirname "$KEY_FILE")"
chmod 700 "$(dirname "$KEY_FILE")"

echo "DeepSeek API key from https://platform.deepseek.com/api_keys"
printf 'Paste the key (hidden, nothing is echoed): ' >&2
IFS= read -rs KEY
echo >&2
if [ -z "${KEY}" ]; then
  echo "empty key, nothing saved" >&2
  exit 1
fi

umask 077
printf '%s' "$KEY" > "${KEY_FILE}.new"
chmod 600 "${KEY_FILE}.new"

# Verify the key with the balance endpoint before keeping it.
if ! curl -s -m 20 -o /tmp/ds-balance.json -w '%{http_code}' \
  -H "Authorization: Bearer $(cat "${KEY_FILE}.new")" \
  https://api.deepseek.com/user/balance | grep -q '^200$'; then
  rm -f "${KEY_FILE}.new" /tmp/ds-balance.json
  echo "DeepSeek rejected that key (nothing saved)" >&2
  exit 1
fi

mv "${KEY_FILE}.new" "${KEY_FILE}"
echo "key saved to ${KEY_FILE} (mode 600)"

echo "balance: $(python3 - <<'PY'
import json
try:
    data = json.load(open("/tmp/ds-balance.json"))
    infos = data.get("balance_infos") or []
    usd = next((i for i in infos if i.get("currency", "USD").upper() == "USD"), None)
    print(f'{usd.get("total_balance")} USD' if usd else "no USD balance reported")
except Exception as exc:
    print("could not read balance:", exc)
PY
)"
rm -f /tmp/ds-balance.json

echo "test call on deepseek/deepseek-flash:"
PI_BIN="$(command -v pi || true)"
if [ -z "$PI_BIN" ]; then
  PI_BIN="$(ls -1 "$HOME"/.local/share/mise/installs/pi/*/pi 2>/dev/null | tail -1)"
fi
if [ -z "$PI_BIN" ] || [ ! -x "$PI_BIN" ]; then
  echo "pi binary not found; key is saved, test call skipped" >&2
  exit 0
fi
if cd /tmp && timeout 120 "$PI_BIN" -p --no-session --provider deepseek --model deepseek-flash \
  "Reply with exactly: OK" 2>&1 | tail -3; then
  echo "direct DeepSeek API is working"
else
  echo "the key is saved but the first call failed; check the message above" >&2
fi
