#!/usr/bin/env bash
# Usage: pick-model.sh ROLE  → prints the model for ROLE (roles.conf) on stdout; a fallback note on stderr.
# Balancing: an OpenCode Go role (impl/oc) falls back to impl-ds (DeepSeek direct API) when OpenCode Go
# is nearly used up, read from the quota cache (~/.cache/pi-orchestra/quota/opencode.json; stale > 2h =
# treated as unknown = OK). If no DeepSeek direct key is present, it falls back to impl-sonnet.
set -euo pipefail
ROLE="${1:?usage: pick-model.sh ROLE}"
ROLES_FILE="$(dirname "${BASH_SOURCE[0]}")/../roles.conf"
model_of() { awk -v r="$1" '$1 == r && $1 !~ /^#/ {print $2; exit}' "$ROLES_FILE" 2>/dev/null; }
M="$(model_of "$ROLE")"; [[ -n "$M" ]] || { echo "unknown role: $ROLE (see $ROLES_FILE)" >&2; exit 2; }
if [[ "$M" == opencode-go/* && "${LEAD_OC_FALLBACK:-1}" != 0 ]]; then
  Q="${LEAD_QUOTA_DIR:-$HOME/.cache/pi-orchestra/quota}/opencode.json"
  MIN="${LEAD_OC_MIN_LEFT:-15}"
  left="$(jq -r --argjson now "$(date +%s)000" 'if (.fetchedAt // 0) < ($now - 7200000) then "" else ([.rollingLeft, .weeklyLeft] | map(select(. != null)) | min // "") end' "$Q" 2>/dev/null || true)"
  if [[ -n "$left" && "$left" -lt "$MIN" ]]; then
    # The direct API is only a usable fallback while the DeepSeek account has credit.
    DS_KEY="${LEAD_DS_KEY:-/home/baha/.config/pi/deepseek.key}"
    DS_BAL="$(jq -r '.balance // 0' "${LEAD_QUOTA_DIR:-$HOME/.cache/pi-orchestra/quota}/deepseek.json" 2>/dev/null || echo 0)"
    if [[ -s "$DS_KEY" ]] && awk "BEGIN{exit !($DS_BAL > 0)}"; then
      echo "note: OpenCode Go has ${left}% left (< ${MIN}%); using impl-ds-api (DeepSeek direct) for role ${ROLE}" >&2
      M="$(model_of impl-ds-api)"
    else
      echo "note: OpenCode Go has ${left}% left (< ${MIN}); using impl-sonnet for role ${ROLE}" >&2
      M="$(model_of impl-sonnet)"
    fi
  fi
fi
echo "$M"
