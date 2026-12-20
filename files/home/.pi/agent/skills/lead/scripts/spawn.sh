#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

SLUG=""
BRIEF=""
REPO=""
REPO_NAME=""
BASE=""
ROLE="impl"
ROLE_GIVEN=0
MODEL=""
ALLOW_OVERRIDE=0
ALLOW_OVER_CAP=0
DRY_RUN=0
RESPAWN=0
PIN_TMP=""
# A staged respawn brief never outlives the run: a refused or failed respawn leaves no temp behind.
trap '[[ -z "${PIN_TMP:-}" ]] || rm -f -- "$PIN_TMP"' EXIT
USAGE='Usage: spawn.sh --slug S --brief FILE [--repo ROOT] [--repo-name NAME] [--base BRANCH] [--role impl|impl-sonnet|complex|review|mech|oc] [--model ID --allow-model-override] [--allow-over-cap] [--setup CMD] [--group NAME [--next]] [--no-watch] [--respawn] [--dry-run]'
SETUP=""
WATCH=1
GROUP=""
GROUP_GIVEN=0
NEXT=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --slug) SLUG="${2:?}"; shift 2 ;;
    --brief) BRIEF="${2:?}"; shift 2 ;;
    --repo) REPO="${2:?}"; shift 2 ;;
    --repo-name) REPO_NAME="${2:?}"; shift 2 ;;
    --base) BASE="${2:?}"; shift 2 ;;
    --role) ROLE="${2:?}"; ROLE_GIVEN=1; shift 2 ;;
    --model) MODEL="${2:?}"; shift 2 ;;
    --allow-model-override) ALLOW_OVERRIDE=1; shift ;;
    --allow-over-cap) ALLOW_OVER_CAP=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --respawn) RESPAWN=1; shift ;;
    --setup) SETUP="${2:?}"; shift 2 ;;
    --no-watch) WATCH=0; shift ;;
    --group) GROUP="${2:?}"; GROUP_GIVEN=1; shift 2 ;;
    --next) NEXT=1; shift ;;
    --wake) echo "note: --wake is deprecated and ignored; the lead chat auto-wakes (LEAD_AUTOWAKE, /autowake)" >&2; shift ;;
    -h|--help)
      usage_die "$USAGE"
      ;;
    *) usage_die "$USAGE" ;;
  esac
done

[[ -n "$SLUG" && -n "$BRIEF" ]] || usage_die "$USAGE"
validate_slug "$SLUG"
[[ -z "$GROUP" ]] || validate_group "$GROUP"

ROLES_FILE="$SCRIPT_DIR/../roles.conf"
BRIEF_PY="$SCRIPT_DIR/../lib/brief.py"
for dependency in hc jq python3; do
  command -v "$dependency" >/dev/null || { echo "missing dependency: $dependency" >&2; exit 1; }
done
[[ -f "$BRIEF" ]] || { echo "brief file not found: $BRIEF" >&2; exit 2; }
# The header is the contract: it is validated before any side effect (no worktree, no terminal).
HEADER_JSON="$(python3 "$BRIEF_PY" check "$BRIEF" --slug "$SLUG" --roles "$ROLES_FILE")" || exit 2
HEADER_ROLE=""
HEADER_GROUP=""
if [[ "$HEADER_JSON" == null ]]; then
  echo "note: brief has no header; verify will only check commits and a clean tree" >&2
else
  HEADER_ROLE="$(jq -r '.role // ""' <<<"$HEADER_JSON")"
  HEADER_GROUP="$(jq -r '.group // ""' <<<"$HEADER_JSON")"
fi
if [[ "$ROLE_GIVEN" == 0 && -n "$HEADER_ROLE" ]]; then
  ROLE="$HEADER_ROLE"
fi
if [[ "$GROUP_GIVEN" == 0 && -n "$HEADER_GROUP" ]]; then
  GROUP="$HEADER_GROUP"
fi
# A fresh spawn must not silently contradict the approved brief. A --respawn escalates the role on
# purpose (fix round 3/4) and keeps the state's group, so the header is informational there.
if [[ "$RESPAWN" == 0 && "$ROLE_GIVEN" == 1 && -n "$HEADER_ROLE" && "$HEADER_ROLE" != "$ROLE" ]]; then
  echo "error: --role $ROLE conflicts with the brief header role $HEADER_ROLE; drop one" >&2
  exit 2
fi
if [[ "$RESPAWN" == 0 && "$GROUP_GIVEN" == 1 && -n "$HEADER_GROUP" && "$HEADER_GROUP" != "$GROUP" ]]; then
  echo "error: --group $GROUP conflicts with the brief header group $HEADER_GROUP; drop one" >&2
  exit 2
fi
[[ -z "$GROUP" ]] || validate_group "$GROUP"

ROLE_MODEL="$("$SCRIPT_DIR/pick-model.sh" "$ROLE")" || exit 2  # quota-aware: OpenCode Go roles fall back to Sonnet when nearly used up
if [[ -n "$MODEL" ]]; then
  [[ "$ALLOW_OVERRIDE" == 1 ]] || { echo "--model requires --allow-model-override; use --role (roles.conf)" >&2; exit 2; }
  echo "WARN: model override ${MODEL} replaces role ${ROLE} (${ROLE_MODEL})" >&2
else
  MODEL="$ROLE_MODEL"
fi

# A visual/UI brief on DeepSeek's fast role often needs a stronger implementer: warn, never block.
# Only the brief body counts, never the header (a check command or path can contain these words).
if [[ "$ROLE" == impl ]]; then
  BRIEF_BODY="$(awk 'NR == 1 && $0 == "---" { header = 1; next } header && $0 == "---" { header = 0; next } !header { print }' "$BRIEF" 2>/dev/null)"
  if grep -Eqi '\b(art[[:space:]]+direction|visual[[:space:]]+design|texture|3d[[:space:]]+model|landing[[:space:]]+page|polish|ux|look[[:space:]]+and[[:space:]]+feel|illustration)\b' <<<"$BRIEF_BODY"; then
    echo "WARN: role impl (DeepSeek) for a visual/UI brief; consider --role complex or --role impl-sonnet" >&2
  fi
fi

PI_BIN="$(command -v pi)" || { echo "pi missing from caller PATH" >&2; exit 1; }
STATE_FILE="$(state_file_for "$SLUG")"

if [[ "$RESPAWN" == 1 ]]; then
  # --respawn continues an existing worker: same slug, same worktree, same branch, same pinned base.
  [[ -z "$REPO" && -z "$BASE" ]] || {
    echo "error: --repo/--base cannot change on --respawn; it continues worktree/${SLUG} from the pinned baseSha" >&2
    exit 2
  }
  [[ -f "$STATE_FILE" ]] || {
    echo "error: no worker state for ${SLUG}; --respawn continues an existing worker (spawn.sh --slug ${SLUG} --brief FILE for a new one)" >&2
    exit 1
  }
  WT_PATH="$(jq -r '.worktreePath // empty' "$STATE_FILE")"
  [[ -n "$WT_PATH" && -d "$WT_PATH" ]] || {
    echo "error: worktree ${WT_PATH:-unknown} for ${SLUG} is missing; --respawn needs the existing worktree (restore it, or close.sh ${SLUG} and spawn fresh)" >&2
    exit 1
  }
  REPO="$(jq -r '.repoRoot // empty' "$STATE_FILE")"
  if [[ -z "$REPO" ]]; then
    REPO="$(git -C "$WT_PATH" rev-parse --path-format=absolute --git-common-dir 2>/dev/null | xargs -r dirname)" || true
  fi
  [[ -n "$REPO" ]] || {
    echo "error: worker state for ${SLUG} has no repoRoot and ${WT_PATH} is not a git worktree; close.sh ${SLUG} and spawn fresh" >&2
    exit 1
  }
  BASE="$(jq -r '.base // empty' "$STATE_FILE")"
  BASE="${BASE:-master}"
  BASE_SHA="$(jq -r '.baseSha // empty' "$STATE_FILE")"
  [[ -n "$BASE_SHA" ]] || {
    echo "error: worker state for ${SLUG} has no baseSha; --respawn continues only a worker spawned with a pinned base (close.sh ${SLUG} and spawn fresh)" >&2
    exit 1
  }
  branch_worktree_exists "$REPO" "$SLUG" || {
    echo "error: branch worktree/${SLUG} is missing from ${REPO}; --respawn continues the same branch (restore it, or close.sh ${SLUG} and spawn fresh)" >&2
    exit 1
  }
  STATE_GROUP="$(jq -r '.group // empty' "$STATE_FILE")"
  [[ -n "$GROUP" || -z "$STATE_GROUP" ]] || GROUP="$STATE_GROUP"
else
  if [[ -z "$REPO" ]]; then
    REPO="$(git rev-parse --show-toplevel)"
  fi
  if [[ -z "$BASE" ]]; then
    BASE="$(git -C "$REPO" branch --show-current)"
  fi

  [[ -n "$BASE" ]] || { echo "detached HEAD: supply --base" >&2; exit 1; }
  BASE_SHA="$(git -C "$REPO" rev-parse --verify "${BASE}^{commit}" 2>/dev/null)" || {
    echo "error: base '${BASE}' is not a commit in ${REPO}; pass --base with the branch, tag or sha to fork from" >&2
    exit 1
  }

  if branch_worktree_exists "$REPO" "$SLUG"; then
    echo "branch worktree/${SLUG} already exists in repo" >&2
    exit 1
  fi
  if agent_name_exists "$SLUG"; then
    echo "hc terminal named ${SLUG} already exists" >&2
    exit 1
  else
    rc=$?
    [[ "$rc" -eq 1 ]] || { echo "hc inventory failed; no worktree created" >&2; exit 1; }
  fi
fi

resolve_repo_name() {
  if [[ -n "$REPO_NAME" ]]; then
    printf '%s\n' "$REPO_NAME"
    return
  fi
  local base
  base="$(basename "$REPO")"
  case "$base" in
    src|repo|code|app) basename "$(dirname "$REPO")" ;;
    *) printf '%s\n' "$base" ;;
  esac
}
# merge_state_json FILE JQ-FILTER [jq args...]: atomic in-place merge under the worker's state
# lock (adds keys, never drops any), so a respawn cannot swallow a concurrent fix round.
merge_state_json() {
  local file="$1" filter="${2:?}" slug
  shift 2
  slug="$(basename "${file%.json}")"
  [[ "$(state_file_for "$slug")" == "$file" ]] \
    || { echo "refuse: ${file} is not a worker state file" >&2; return 1; }
  update_worker_state "$slug" "$filter" "$@"
}

if [[ "$RESPAWN" == 0 ]]; then
  REPO_NAME="$(resolve_repo_name)"
  WT_PATH="$HOME/.herdr/worktrees/${REPO_NAME}/${SLUG}"
fi
LEAD_TERMINAL="${HC_TERMINAL_ID:-}"
LEAD_CWD="$PWD"
if [[ "$RESPAWN" == 1 ]]; then
  # The registration keeps its lead; use it when this shell has no lead terminal of its own.
  if [[ -z "$LEAD_TERMINAL" ]]; then
    LEAD_TERMINAL="$(jq -r '.lead.terminal // empty' "$STATE_FILE")"
    LEAD_CWD="$(jq -r '.lead.cwd // empty' "$STATE_FILE")"
    LEAD_CWD="${LEAD_CWD:-$PWD}"
  fi
  LEDGER_PROJECT_NAME="$(jq -r '.ledgerProject // empty' "$STATE_FILE")"
  [[ -n "$LEDGER_PROJECT_NAME" ]] || LEDGER_PROJECT_NAME="$(basename "$REPO")"
else
  LEDGER_PROJECT_NAME="$("$SCRIPT_DIR/ledger.sh" project 2>/dev/null || true)"
fi

if [[ "$RESPAWN" == 0 && "$ALLOW_OVER_CAP" == 0 ]]; then
  LIVE_WORKERS="$(count_live_workers "$SLUG")"
  MAX_WORKERS="${LEAD_MAX_WORKERS:-8}"
  [[ "$MAX_WORKERS" =~ ^[0-9]+$ ]] || MAX_WORKERS=8
  if (( LIVE_WORKERS >= MAX_WORKERS )); then
    echo "refuse: ${LIVE_WORKERS} live workers for this lead (cap ${MAX_WORKERS}, LEAD_MAX_WORKERS); pass --allow-over-cap to spawn ${SLUG}" >&2
    exit 1
  fi
fi

if [[ "$DRY_RUN" == 1 ]]; then
  echo "dry-run: no worktree or terminal created"
  echo "role=${ROLE}"
  echo "model=${MODEL}"
  echo "path=${WT_PATH}"
  echo "branch=worktree/${SLUG}"
  echo "base=${BASE}"
  echo "base_sha=${BASE_SHA}"
  if [[ "$HEADER_JSON" == null ]]; then echo "header=none"; else echo "header=ok"; fi
  echo "group=${GROUP:-solo}${NEXT:+ (next)}"
  if [[ "$RESPAWN" == 1 ]]; then
    echo "respawn=1 (same worktree and branch; the old terminal and watcher are stopped, then a ${MODEL} Pi gets the pinned brief)"
  fi
  exit 0
fi

if [[ "$RESPAWN" == 0 ]]; then
  # Existing ~/.herdr/worktrees directories are user data: never replace them.
  [[ ! -e "$WT_PATH" ]] || { echo "worktree path already exists: $WT_PATH" >&2; exit 1; }
fi
BRIEF_DIR="$(state_dir)/briefs"
guard_state_write "$BRIEF_DIR" || exit 1
if [[ "$RESPAWN" == 0 ]]; then
  git -C "$REPO" worktree add -b "worktree/${SLUG}" "$WT_PATH" "$BASE_SHA"
fi
# The pinned brief is what the worker reads: base fixed to the sha it was branched from.
# A fresh spawn writes it only after the worktree add succeeded, so a failed add leaves no orphan brief.
mkdir -p "$BRIEF_DIR"
chmod 700 "$BRIEF_DIR" 2>/dev/null || true
PINNED_BRIEF="$BRIEF_DIR/${SLUG}.md"
PIN_STAGE="$PINNED_BRIEF"
if [[ "$RESPAWN" == 1 ]]; then
  # The worker's own brief survives a refused respawn: this round's text is pinned to a temp file
  # and only replaces ${SLUG}.md once the new Pi runs. The pristine brief is kept next to it as
  # ${SLUG}.base.md, so each round is that base plus its own findings, never round on round.
  BASE_BRIEF="$BRIEF_DIR/${SLUG}.base.md"
  if [[ ! -e "$BASE_BRIEF" && -f "$PINNED_BRIEF" ]]; then
    guard_state_write "$BASE_BRIEF" || exit 1
    cp -p -- "$PINNED_BRIEF" "$BASE_BRIEF" || {
      echo "error: could not keep the original brief as ${BASE_BRIEF}; the next round would stack on the last one" >&2
      exit 1
    }
  fi
  PIN_STAGE="$(mktemp "$BRIEF_DIR/.${SLUG}.md.XXXXXX")" || {
    echo "error: could not stage a new brief in ${BRIEF_DIR}; check permissions" >&2
    exit 1
  }
  PIN_TMP="$PIN_STAGE"
fi
python3 "$BRIEF_PY" pin "$BRIEF" --base "$BASE_SHA" --out "$PIN_STAGE" \
  --worktree "$WT_PATH" --main "$REPO" --branch "worktree/${SLUG}" >/dev/null || {
  echo "error: could not pin the brief to ${PIN_STAGE}" >&2
  exit 1
}
# The stored header must name the pinned sha, not the empty base the brief was authored with.
if [[ "$HEADER_JSON" != null ]]; then
  HEADER_JSON="$(jq -c --arg sha "$BASE_SHA" '.base = $sha' <<<"$HEADER_JSON")"
fi
WORKSPACE_ID="$SLUG"

if [[ "$RESPAWN" == 1 ]]; then
  # The old Pi and its watcher hold the slug's hc name: both go before the new one starts.
  # Every hc failure here is fatal: reading "no old terminal" out of an hc error starts a
  # second Pi in the same worktree.
  OLD_TERMINAL="$(terminal_for_state "$STATE_FILE" 2>/dev/null)" || {
    echo "refuse: could not resolve the old terminal for ${SLUG} (none or several named ${SLUG}, or hc ls failed); inspect hc ls, then close.sh ${SLUG} and spawn fresh" >&2
    exit 1
  }
  OLD_INFO=""
  GET_RC=0
  OLD_INFO="$(hc get "$OLD_TERMINAL" 2>/dev/null)" || GET_RC=$?
  if [[ "$GET_RC" -eq 3 ]]; then
    OLD_INFO=""  # hc says the old terminal is not there: nothing to kill
  elif [[ "$GET_RC" -ne 0 ]]; then
    echo "refuse: hc get ${OLD_TERMINAL} failed (exit ${GET_RC}), so the old ${SLUG} terminal may still be live; inspect it before retrying" >&2
    exit 1
  fi
  if [[ -n "$OLD_INFO" ]]; then
    if ! jq -e --arg slug "$SLUG" --arg cwd "$WT_PATH" '.cwd == $cwd and .labels["dotfiles.worker"] == $slug' <<<"$OLD_INFO" >/dev/null; then
      echo "refuse: terminal ${OLD_TERMINAL} is not ${SLUG} (cwd or dotfiles.worker differs); inspect hc get ${OLD_TERMINAL}, then close.sh ${SLUG}" >&2
      exit 1
    fi
  fi
  # The watcher goes first, like close.sh: no notice from the Pi this respawn replaces.
  stop_watcher "$SLUG"
  if [[ -n "$OLD_INFO" ]]; then
    if [[ "$(jq -r '.state // empty' <<<"$OLD_INFO")" == live ]]; then
      hc kill "$OLD_TERMINAL" >/dev/null 2>&1 || true
    fi
    hc rm "$OLD_TERMINAL" >/dev/null 2>&1 || true
  fi
else
  SETUP_LOG_DIR="$HOME/.pi/agent/state/worktree-setup"
  guard_state_write "$SETUP_LOG_DIR" || exit 1
  mkdir -p "$SETUP_LOG_DIR"
  chmod 700 "$SETUP_LOG_DIR" 2>/dev/null || true
  SETUP_LOG="$SETUP_LOG_DIR/${SLUG}.log"
  ( umask 077; : >"$SETUP_LOG" )
  if [[ -f "$REPO/.herdr/worktree-setup.sh" ]]; then
    if ! (cd "$WT_PATH" && REPO_ROOT="$REPO" bash "$REPO/.herdr/worktree-setup.sh" >>"$SETUP_LOG" 2>&1); then
      echo "setup failed; log: $SETUP_LOG" >&2
      exit 1
    fi
  fi
  if [[ -n "$SETUP" ]]; then
    if ! (cd "$WT_PATH" && bash -c "$SETUP" >>"$SETUP_LOG" 2>&1); then
      echo "setup failed; log: $SETUP_LOG" >&2
      exit 1
    fi
  fi
fi

# The worker's Pi gets its two guard paths in the environment: worker-guard.ts refuses a write or
# edit that resolves into the main checkout instead of the worktree (shell-quoted, so a path with a
# space cannot split the launcher).
LAUNCH="$(python3 - "$PI_BIN" "$MODEL" "$WT_PATH" "$REPO" <<'PY'
from pathlib import Path
import shlex
import sys
pi, model, worktree, main = sys.argv[1:]
guard = 'LEAD_WORKER_WORKTREE=' + shlex.quote(worktree) + ' LEAD_WORKER_MAIN=' + shlex.quote(main) + ' '
print('PATH=' + shlex.quote(str(Path(pi).parent)) + ':$PATH ' + guard + 'exec ' + shlex.join([pi, '--model', model]))
PY
)"
CREATE_OUT="$(hc run --bg --no-parent --name "$SLUG" --cwd "$WT_PATH" \
  --label "herdr.space=$SLUG" --label "herdr.tab=$SLUG:t1" \
  --label "ovis.workspace=$SLUG" --label "ovis.tab=worker" --label "ovis.pane=$SLUG" \
  --label "dotfiles.worker=$SLUG" "$LAUNCH")"
TERMINAL="$(jq -er '.address' <<<"$CREATE_OUT")"
if [[ "$RESPAWN" == 1 ]]; then
  # The worker's own brief is replaced only now: a refused or failed respawn left it untouched.
  if ! mv -f -- "$PIN_STAGE" "$PINNED_BRIEF"; then
    echo "error: could not move the respawn brief into ${PINNED_BRIEF}; the new terminal is ${TERMINAL}" >&2
    exit 1
  fi
  PIN_TMP=""
  # Merge, never rewrite: baseSha, fix, plan, adoptedFrom, lead, group and next survive the respawn.
  merge_state_json "$STATE_FILE" \
    '. + {terminal:$terminal, spawnedAt:$at, respawnedAt:$at, role:$role, model:$model,
           brief:$brief, header:$header}' \
    --arg terminal "$TERMINAL" --arg at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    --arg role "$ROLE" --arg model "$MODEL" --arg brief "$PINNED_BRIEF" \
    --argjson header "$HEADER_JSON" || {
    echo "error: could not update ${STATE_FILE} after the respawn; the new terminal is ${TERMINAL}" >&2
    exit 1
  }
else
  write_worker_state "$SLUG" "$TERMINAL" "$WT_PATH" "$BASE" "$REPO" "$LEAD_TERMINAL" "$LEAD_CWD" "$GROUP" "$NEXT" "$LEDGER_PROJECT_NAME" "$BASE_SHA" "$PINNED_BRIEF" "$HEADER_JSON" || exit 1
  # What the main checkout already carried before this worker existed (the lead's work in progress,
  # another worker's leftovers). verify ignores these paths, so only a file this worker dirties in
  # the main checkout can fail it. Recorded once, on a fresh spawn: a respawn merges the new keys
  # into the state and never rewrites this baseline (the worker may already be the reason for it).
  main_dirty_json() {
    local repo="$1"
    git --no-optional-locks -C "$repo" status --porcelain -uall -z 2>/dev/null | python3 -c '
import json, sys
fields = sys.stdin.buffer.read().decode("utf-8", "replace").split("\0")
paths, index = [], 0
while index < len(fields):
    entry = fields[index]
    index += 1
    if len(entry) < 4:
        continue
    if "R" in entry[:2] or "C" in entry[:2]:
        index += 1
    paths.append(entry[3:])
print(json.dumps(sorted(set(paths))))
'
  }
  MAIN_DIRTY_JSON="$(main_dirty_json "$REPO")" || MAIN_DIRTY_JSON=""
  [[ "$MAIN_DIRTY_JSON" == \[* ]] || MAIN_DIRTY_JSON="[]"
  merge_state_json "$STATE_FILE" '. + {mainDirtyAtSpawn:$dirty, role:$role, model:$model}' \
    --argjson dirty "$MAIN_DIRTY_JSON" --arg role "$ROLE" --arg model "$MODEL" || {
    echo "error: could not record role ${ROLE} in ${STATE_FILE}" >&2
    exit 1
  }
  # Ledger stays true without the lead remembering: report.sh done|failed and close.sh resolve this item.
  if [[ -n "$LEDGER_PROJECT_NAME" && -f "${LEDGER_DIR:-$HOME/.pi/agent/state/ledger}/${LEDGER_PROJECT_NAME}.json" ]]; then
    "$SCRIPT_DIR/ledger.sh" --project "$LEDGER_PROJECT_NAME" add running \
      "worker ${SLUG} running${GROUP:+ (group ${GROUP})}" --ref "$SLUG" >/dev/null 2>&1 || true
  fi
fi

# hc wait ends when Pi first reports; a second wait covers a report that was not yet "idle" (still starting).
READY=""
for _ in 1 2 3; do
  hc wait "$TERMINAL" --timeout 60 >/dev/null || true
  READY="$(hc get "$TERMINAL")"
  if jq -e '.state == "live" and .status.app == "pi" and (.status.state == "idle" or .status.state == "done")' <<<"$READY" >/dev/null; then
    break
  fi
  READY=""
done
if [[ -z "$READY" ]]; then
  echo "worker not ready (status: $(hc get "$TERMINAL" | jq -c '.status')); inspect hc read $TERMINAL before sending its brief" >&2
  exit 1
fi

# Before the first prompt, so no turn can end unseen. A failure here never blocks the worker.
if [[ "$WATCH" == 0 ]]; then
  echo "no completion watcher (--no-watch): ${SLUG} will not report back; use status.sh or hc read ${TERMINAL}" >&2
elif [[ -n "$LEAD_TERMINAL" ]]; then
  "$SCRIPT_DIR/watch.sh" "$SLUG" || echo "WARN: no completion watcher; run watch.sh ${SLUG} or check status.sh yourself" >&2
  ensure_feed "$LEAD_TERMINAL" "$LEAD_CWD" || true
else
  echo "WARN: spawned outside an hc terminal, so nobody is told when ${SLUG} finishes; run: watch.sh ${SLUG} --lead <your HC_TERMINAL_ID>" >&2
fi

# The brief counts as delivered only when the worker starts a turn: hc send reporting success is not
# proof (a text that looks like an option used to be refused outright), so watch `.turn` and the
# status instead of trusting the exit code alone. LEAD_SPAWN_START_TIMEOUT (default 40 s) bounds that.
TURN_BEFORE="$(jq -r '.turn // 0' <<<"$READY" 2>/dev/null || true)"
[[ "$TURN_BEFORE" =~ ^[0-9]+$ ]] || TURN_BEFORE=0
START_REASON=""
if ! "$SCRIPT_DIR/prompt.sh" "$SLUG" --file "$PINNED_BRIEF"; then
  START_REASON="prompt.sh could not send it"
else
  START_TIMEOUT="${LEAD_SPAWN_START_TIMEOUT:-40}"
  [[ "$START_TIMEOUT" =~ ^[0-9]+$ ]] || START_TIMEOUT=40
  START_DEADLINE=$(( SECONDS + START_TIMEOUT ))
  STARTED=0
  while :; do
    PROMPT_INFO="$(hc get "$TERMINAL" 2>/dev/null || true)"
    if [[ -n "$PROMPT_INFO" ]]; then
      TURN_NOW="$(jq -r '.turn // 0' <<<"$PROMPT_INFO" 2>/dev/null || true)"
      if jq -e '.status.state == "working"' <<<"$PROMPT_INFO" >/dev/null 2>&1; then
        STARTED=1
      fi
      if [[ "$TURN_NOW" =~ ^[0-9]+$ ]] && (( TURN_NOW > TURN_BEFORE )); then
        STARTED=1
      fi
      if (( STARTED == 1 )); then
        break
      fi
    fi
    (( SECONDS < START_DEADLINE )) || break
    sleep 2
  done
  if (( STARTED == 0 )); then
    START_REASON="no turn started within ${START_TIMEOUT} s"
  fi
fi

echo "slug=${SLUG}"
echo "branch=worktree/${SLUG}"
echo "path=${WT_PATH}"
echo "terminal=${TERMINAL}"
echo "workspace=${WORKSPACE_ID}"
echo "model=${MODEL}"
if [[ -n "$START_REASON" ]]; then
  # The very last line, on stdout like the ones above, so `spawn.sh … 2>&1 | tail -1` still shows the
  # fix: whoever reads only the tail sees that the brief never landed instead of five idle workers.
  echo "ERROR: ${SLUG} did not receive its brief (${START_REASON}); run: tell.sh ${SLUG} --file ${PINNED_BRIEF}"
  exit 1
fi
echo "started=yes"
