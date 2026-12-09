#!/usr/bin/env bash
# Report CLI auth presence without printing secrets.
set -u

ok=0
missing=0

record() {
  local status=$2
  printf '%s  %s  %s\n' "$1" "$status" "$3"
  case "$status" in
    OK) ok=$((ok + 1)) ;;
    *) missing=$((missing + 1)) ;;
  esac
}

check_gh() {
  if ! command -v gh >/dev/null 2>&1; then
    record gh NOT-INSTALLED "gh not on PATH"
    return
  fi
  if timeout 15 gh auth status >/dev/null 2>&1; then
    record gh OK "logged in"
  else
    record gh MISSING "not logged in"
  fi
}

check_wrangler() {
  if [[ -n ${CLOUDFLARE_API_TOKEN:-} ]]; then
    record wrangler OK "env var set"
    return
  fi
  if ! command -v wrangler >/dev/null 2>&1; then
    record wrangler NOT-INSTALLED "wrangler not on PATH"
    return
  fi
  if timeout 15 wrangler whoami >/dev/null 2>&1; then
    record wrangler OK "logged in"
  else
    record wrangler MISSING "not logged in"
  fi
}

check_vercel() {
  if [[ -n ${VERCEL_TOKEN:-} ]]; then
    record vercel OK "env var set"
    return
  fi
  if ! command -v vercel >/dev/null 2>&1; then
    record vercel NOT-INSTALLED "vercel not on PATH"
    return
  fi
  if timeout 15 vercel whoami >/dev/null 2>&1; then
    record vercel OK "logged in"
  else
    record vercel MISSING "not logged in"
  fi
}

check_aws() {
  if ! command -v aws >/dev/null 2>&1; then
    record aws NOT-INSTALLED "aws not on PATH"
    return
  fi
  local profiles
  if ! profiles=$(timeout 15 aws configure list-profiles 2>/dev/null); then
    record aws ERROR "list-profiles failed"
    return
  fi
  local names=()
  local line
  while IFS= read -r line; do
    [[ -z $line ]] && continue
    names+=("$line")
  done <<<"$profiles"
  if ((${#names[@]} == 0)); then
    record aws MISSING "no profiles"
  else
    local joined
    joined=$(IFS=,; printf '%s' "${names[*]}")
    record aws OK "profiles: ${joined}"
  fi
}

check_nextcloud() {
  if [[ -n ${NC_AGENT_TOKEN:-} ]]; then
    record nextcloud OK "env var set"
    return
  fi
  if ! command -v secret-tool >/dev/null 2>&1; then
    record nextcloud NOT-INSTALLED "secret-tool not on PATH"
    return
  fi
  if timeout 15 secret-tool lookup service nextcloud-agent account agent >/dev/null 2>&1; then
    record nextcloud OK "keyring entry"
  else
    record nextcloud MISSING "no keyring entry"
  fi
}

check_gh
check_wrangler
check_vercel
check_aws
check_nextcloud

printf '%d ok, %d missing\n' "$ok" "$missing"
