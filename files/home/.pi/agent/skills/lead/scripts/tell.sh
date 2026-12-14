#!/usr/bin/env bash
# Send one message to a worker's Pi chat and nothing else. The only safe way to reach a worker:
# the watcher terminal (lw-<slug>, program python/sh) is never a target, because the address is
# resolved from the state file, the unique live name (= slug), ownership label and Pi app.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

USAGE="Usage: tell.sh SLUG (--file FILE | TEXT...)"
NO_TERMINAL_FIX="respawn it (fix.sh) or close it (close.sh)"

if [[ $# -lt 1 ]]; then
  usage_die "$USAGE"
fi
SLUG="$1"
shift

MSG_FILE=""
TEXT_ARGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --file) [[ $# -ge 2 ]] || usage_die "$USAGE"; MSG_FILE="$2"; shift 2 ;;
    -h|--help) usage_die "$USAGE" ;;
    --) shift; TEXT_ARGS+=("$@"); break ;;
    # Every other word is text: a message may legitimately start with a dash (- also fix X).
    *) TEXT_ARGS+=("$1"); shift ;;
  esac
done

if [[ -n "$MSG_FILE" && ${#TEXT_ARGS[@]} -gt 0 ]]; then
  usage_die "$USAGE"
fi
if [[ -z "$MSG_FILE" && ${#TEXT_ARGS[@]} -eq 0 ]]; then
  usage_die "$USAGE"
fi
if [[ -n "$MSG_FILE" && ! -f "$MSG_FILE" ]]; then
  echo "file not found: $MSG_FILE" >&2
  exit 2
fi

validate_slug "$SLUG"
STATE_FILE="$(state_file_for "$SLUG")"
[[ -f "$STATE_FILE" ]] || { echo "error: no worker state for ${SLUG}; check the slug (status.sh --all)" >&2; exit 2; }

TERMINAL="$(terminal_for_state "$STATE_FILE" 2>/dev/null)" || { echo "refuse: ${SLUG} has no unique live terminal (none, or several named ${SLUG}); ${NO_TERMINAL_FIX}" >&2; exit 1; }
[[ "$TERMINAL" =~ $LOCAL_TERMINAL_RE ]] || { echo "refuse: ${SLUG} resolves to a non-local terminal (${TERMINAL}); ${NO_TERMINAL_FIX}" >&2; exit 1; }

INFO="$(hc get "$TERMINAL" 2>/dev/null)" || { echo "refuse: ${SLUG} has no live terminal (${TERMINAL}); ${NO_TERMINAL_FIX}" >&2; exit 1; }
EXPECTED_CWD="$(jq -r '.worktreePath // empty' "$STATE_FILE")"
T_STATE="$(jq -r '.state // empty' <<<"$INFO")"
T_APP="$(jq -r '.status.app // empty' <<<"$INFO")"
T_LABEL="$(jq -r '.labels["dotfiles.worker"] // empty' <<<"$INFO")"
T_CWD="$(jq -r '.cwd // empty' <<<"$INFO")"

if [[ "$T_STATE" != live ]]; then
  echo "refuse: ${SLUG} terminal ${TERMINAL} is not live (state=${T_STATE:-unknown}); ${NO_TERMINAL_FIX}" >&2
  exit 1
fi
if [[ "$T_APP" != pi ]]; then
  echo "refuse: ${SLUG} terminal ${TERMINAL} is not a Pi chat (app=${T_APP:-none}); it may be a watcher — check hc get ${TERMINAL}" >&2
  exit 1
fi
if [[ "$T_LABEL" != "$SLUG" ]]; then
  echo "refuse: ${SLUG} terminal ${TERMINAL} is owned by ${T_LABEL:-nobody} (dotfiles.worker); check hc get ${TERMINAL}" >&2
  exit 1
fi
if [[ -n "$EXPECTED_CWD" && "$T_CWD" != "$EXPECTED_CWD" ]]; then
  echo "refuse: ${SLUG} terminal ${TERMINAL} runs in ${T_CWD:-unknown}, not ${EXPECTED_CWD}; check hc get ${TERMINAL}" >&2
  exit 1
fi

if [[ -n "$MSG_FILE" ]]; then
  TEXT="$(<"$MSG_FILE")"
else
  TEXT="${TEXT_ARGS[*]}"
fi
[[ -n "${TEXT//[[:space:]]/}" ]] || usage_die "$USAGE"

# hc send pastes the text and presses Enter; never force a blocked dialog.
# `--` ends hc's options: a brief starts with `---`, which clap would reject as an unknown flag.
# Its stderr is folded into the one refusal line, so a failure is never silent.
HC_ERR=""
if ! HC_ERR="$(hc send "$TERMINAL" -- "$TEXT" 2>&1 >/dev/null)"; then
  HC_ERR="${HC_ERR%%$'\n'*}"
  echo "refuse: hc send to ${TERMINAL} failed${HC_ERR:+ (${HC_ERR})}; inspect hc get/read ${TERMINAL} before retrying" >&2
  exit 1
fi
echo "sent to ${SLUG} (${TERMINAL})"
