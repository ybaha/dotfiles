#!/usr/bin/env bash
# Store the Wiro project key for Pi (Qwen4 35B-A3B Uncensored via https://llm.wiro.ai/v1).
# Paste either `API_KEY` (API Key Only project) or `API_KEY:API_SECRET` (Signature project).
# Read from a hidden prompt, never echoed, saved to ~/.config/pi/wiro.key (mode 0600),
# then checked with one tiny chat call (costs a fraction of a cent) before it is kept.
set -uo pipefail

KEY_FILE="${HOME}/.config/pi/wiro.key"
mkdir -p "$(dirname "$KEY_FILE")"
chmod 700 "$(dirname "$KEY_FILE")"

echo "Wiro project credentials from https://wiro.ai/panel/project"
printf 'Paste the API key (hidden), then Enter: ' >&2
IFS= read -rs KEY; echo >&2
printf 'Paste the API secret (hidden; leave empty for an API Key Only project), then Enter: ' >&2
IFS= read -rs SECRET; echo >&2
KEY="${KEY//[$'\r\n ']/}"; SECRET="${SECRET//[$'\r\n ']/}"
if [ -z "$KEY" ]; then
  echo "empty key, nothing saved" >&2
  read -r -p "press Enter to close" _ || true
  exit 1
fi
[ -n "$SECRET" ] && KEY="${KEY}:${SECRET}"

umask 077
printf '%s' "$KEY" > "${KEY_FILE}.new"
chmod 600 "${KEY_FILE}.new"

code="$(curl -s -m 120 -o /tmp/wiro-test.json -w '%{http_code}' \
  -H "Authorization: Bearer $(cat "${KEY_FILE}.new")" -H 'Content-Type: application/json' \
  -d '{"model":"qwen/qwen4-35b-a3b-uncensored","messages":[{"role":"user","content":"Reply with exactly: OK"}],"max_tokens":64,"reasoning_effort":"low"}' \
  https://llm.wiro.ai/v1/chat/completions)"
if [ "$code" != "200" ]; then
  echo "Wiro answered HTTP $code (nothing saved):" >&2
  head -c 400 /tmp/wiro-test.json >&2; echo >&2
  rm -f "${KEY_FILE}.new" /tmp/wiro-test.json
  read -r -p "press Enter to close" _ || true
  exit 1
fi
rm -f /tmp/wiro-test.json
mv "${KEY_FILE}.new" "$KEY_FILE"
echo "key saved to $KEY_FILE (mode 600) and Wiro accepted it."
echo "In Pi: /model, then pick wiro / qwen/qwen4-35b-a3b-uncensored."
read -r -p "press Enter to close" _ || true
