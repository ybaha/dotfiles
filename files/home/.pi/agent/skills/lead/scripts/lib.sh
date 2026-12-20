# Shared helpers for lead worktree scripts.
# shellcheck shell=bash

: "${SHOW_ALL:=false}"
: "${LEAD_TERMINAL:=}"
: "${LEAD_CWD:=}"

_LEAD_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LEAD_WATCH_PY="$_LEAD_SCRIPT_DIR/watch.py"

# hc addresses are base 36 (t7, t2h, t3s); a machine/ prefix marks another machine.
LOCAL_TERMINAL_RE='^t[0-9a-z]+$'

state_dir() {
  printf '%s' "${WORKTREE_WATCHERS_DIR:-$HOME/.pi/agent/state/worktree-watchers}"
}

resolve_state_fields() {
  local file="$1"
  WT="$(jq -r '.worktreePath // empty' "$file")"
  if [[ -z "$WT" ]]; then
    local log_file
    log_file="$(jq -r '.logFile // empty' "$file")"
    [[ -z "$log_file" ]] || WT="$(dirname "$log_file")"
  fi
  REPO="$(jq -r '.repoRoot // empty' "$file")"
  if [[ -z "$REPO" && -n "$WT" ]]; then
    local common_git
    common_git="$(git -C "$WT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
    [[ -z "$common_git" ]] || REPO="$(dirname "$common_git")"
  fi
  BASE="$(jq -r '.base // empty' "$file")"
  if [[ -z "$BASE" && -n "$REPO" ]]; then
    BASE="$(git -C "$REPO" symbolic-ref --short HEAD 2>/dev/null || true)"
  fi
  BASE="${BASE:-master}"
}

state_file_for() { printf '%s/%s.json' "$(state_dir)" "$1"; }
usage_die() { echo "$1" >&2; exit 2; }

# The logged-in user's real lead state dir, from passwd ($HOME can be faked by tests).
# Returns 1 when no home can be found: callers fail closed rather than guess.
real_state_root() {
  local home=""
  home="$(getent passwd "$(id -un)" 2>/dev/null | cut -d: -f6)" || true
  if [[ -z "$home" ]]; then
    home="$(python3 -c 'import os,pwd;print(pwd.getpwuid(os.getuid()).pw_dir)' 2>/dev/null)" || true
  fi
  [[ -n "$home" ]] || return 1
  realpath -m -- "$home/.pi/agent/state"
}

# guard_state_write PATH: refuse a state write into the real state dir during a test run.
# Mirrors lib/statepath.py guard_write; returns 1 with one stderr line so callers can fail the command.
guard_state_write() {
  local path="$1" root target
  [[ "${PI_LEAD_TEST:-}" == 1 ]] || return 0
  if ! root="$(real_state_root)" || [[ -z "$root" ]]; then
    echo "refuse: test run (PI_LEAD_TEST=1) cannot find the real state dir (no passwd home); point WORKTREE_WATCHERS_DIR, LEDGER_DIR, LEAD_PLANS_DIR, LEAD_REVIEWS_DIR, LEAD_LESSONS_DIR at a temp dir" >&2
    return 1
  fi
  target="$(realpath -m -- "$path")"
  if [[ "$target" == "$root" || "$target" == "$root"/* ]]; then
    echo "refuse: test run (PI_LEAD_TEST=1) tried to write the real state dir: $path; point WORKTREE_WATCHERS_DIR, LEDGER_DIR, LEAD_PLANS_DIR, LEAD_REVIEWS_DIR, LEAD_LESSONS_DIR at a temp dir" >&2
    return 1
  fi
  return 0
}

LEAD_MATCH_JQ='.lead.terminal == $p or .lead.cwd == $c'

matches_lead() {
  local f="$1"
  if [[ "$SHOW_ALL" == true ]]; then
    return 0
  fi
  if [[ -n "$LEAD_TERMINAL" ]]; then
    jq -e --arg p "$LEAD_TERMINAL" --arg c "$LEAD_CWD" "$LEAD_MATCH_JQ" "$f" >/dev/null 2>&1
  else
    jq -e --arg c "$LEAD_CWD" '.lead.cwd == $c' "$f" >/dev/null 2>&1
  fi
}

# count_live_workers [EXCLUDE_SLUG]: live workers belonging to this lead (matches_lead), from
# the lead state files and one `hc ls`; never counts the excluded slug or a finished terminal.
# Done-but-unclosed workers still have a live terminal and count toward the cap.
count_live_workers() {
  local exclude="${1:-}" dir inventory f slug terminal count=0
  local -a files=()
  dir="$(state_dir)"
  [[ -d "$dir" ]] || { printf '0'; return 0; }
  shopt -s nullglob
  files=("$dir"/*.json)
  shopt -u nullglob
  ((${#files[@]} > 0)) || { printf '0'; return 0; }
  if ! inventory="$(hc ls 2>/dev/null)"; then
    echo "worker count unavailable (hc ls failed), cap not enforced" >&2
    printf '0'
    return 0
  fi
  for f in "${files[@]}"; do
    [[ -f "$f" && ! -L "$f" ]] || continue
    slug="$(jq -r '.slug // empty' "$f" 2>/dev/null)" || continue
    [[ -n "$slug" && "$slug" != "$exclude" ]] || continue
    (validate_slug "$slug") >/dev/null 2>&1 || continue
    matches_lead "$f" || continue
    terminal="$(jq -r '.terminal // empty' "$f")"
    jq -e --arg n "$slug" --arg t "$terminal" \
      '.terminals | any(.state == "live" and (.name == $n or ($t != "" and .address == $t)))' \
      <<<"$inventory" >/dev/null 2>&1 || continue
    count=$((count + 1))
  done
  printf '%s' "$count"
}

validate_slug() {
  local slug="$1"
  [[ "$slug" =~ ^[a-z0-9]+(-[a-z0-9]+)*$ && ${#slug} -le 16 ]] || usage_die "invalid slug (kebab-case, max 16): $slug"
}

agent_name_exists() {
  local terminals
  terminals="$(hc ls)" || return 2
  jq -e --arg n "$1" '.terminals | any(.name == $n and .state == "live")' <<<"$terminals" >/dev/null
}

terminal_for_state() {
  local terminal slug inventory replacement
  terminal="$(jq -r '.terminal // empty' "$1")"
  [[ "$terminal" =~ $LOCAL_TERMINAL_RE ]] || { echo "state has no local hc terminal; migrate legacy state manually" >&2; return 1; }
  slug="$(jq -r '.slug' "$1")"
  inventory="$(hc ls)" || return 1
  # A Pi restart changes the address but preserves its unique live name.
  # Callers still verify cwd and dotfiles.worker before any input or close.
  replacement="$(jq -er --arg n "$slug" '[.terminals[] | select(.name == $n and .state == "live")] | if length == 1 then .[0].address elif length == 0 then "" else error("ambiguous worker name") end' <<<"$inventory")" || return 1
  terminal="${replacement:-$terminal}"
  [[ "$terminal" =~ $LOCAL_TERMINAL_RE ]] || { echo "refuse non-local hc target" >&2; return 1; }
  printf '%s' "$terminal"
}

branch_worktree_exists() {
  git -C "$1" show-ref --verify --quiet "refs/heads/worktree/${2}"
}

count_dirty_excluding_herdr() {
  local count=0 line path
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ -z "$line" ]] && continue
    path="${line:3}"
    path="${path%% *}"
    [[ "$path" == .herdr-* ]] && continue
    # The commit hook rewrites this file in every worktree; it is never committed.
    [[ "$path" == .changelog/pending.md ]] && continue
    count=$((count + 1))
  done < <(git -C "$1" status --porcelain)
  echo "$count"
}

has_uncommitted_non_herdr() { [[ "$(count_dirty_excluding_herdr "$1")" -gt 0 ]]; }

is_branch_merged_into_base() {
  git -C "$1" merge-base --is-ancestor "worktree/${2}" "$3"
}

# write_worker_state SLUG TERMINAL WT BASE REPO LEAD LEAD_CWD [GROUP] [NEXT] [LEDGER_PROJECT]
#                    [BASE_SHA] [BRIEF_PATH] [HEADER_JSON]
# BASE_SHA/BRIEF_PATH/HEADER_JSON default to null; HEADER_JSON is the brief.py `check` output.
write_worker_state() {
  local slug="$1" terminal="$2" wt="$3" base="$4" repo="$5" lead="$6" lead_cwd="$7"
  local group="${8:-}" next="${9:-}" ledger_project="${10:-}"
  local base_sha="${11:-}" brief_path="${12:-}" header_json="${13:-}"
  local dir tmp
  dir="$(state_dir)"
  guard_state_write "${dir}/${slug}.json" || return 1
  mkdir -p "$dir"
  tmp="${dir}/.${slug}.json.$$"
  jq -n --arg slug "$slug" --arg terminal "$terminal" --arg wt "$wt" \
    --arg base "$base" --arg repo "$repo" --arg lead "$lead" --arg cwd "$lead_cwd" \
    --arg at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --arg group "$group" --arg ledger "$ledger_project" \
    --arg baseSha "$base_sha" --arg brief "$brief_path" --argjson header "${header_json:-null}" \
    --argjson next "$([[ -n "$next" && "$next" != 0 ]] && echo true || echo false)" \
    '{slug:$slug, terminal:$terminal, worktreePath:$wt, base:$base, repoRoot:$repo,
      space:$slug, spawnedAt:$at, lead:{terminal:$lead, cwd:$cwd},
      group:(if $group == "" then null else $group end), next:$next,
      baseSha:(if $baseSha == "" then null else $baseSha end),
      brief:(if $brief == "" then null else $brief end), header:$header}
     + (if $ledger != "" then {ledgerProject:$ledger} else {} end)' >"$tmp"
  mv "$tmp" "${dir}/${slug}.json"
}

# update_worker_state SLUG JQ_FILTER [jq args...]: one guarded merge of an existing worker state.
# The read/filter/write/rename runs under <state>/<slug>.json.lock, the same file fixloop.py holds
# for a whole round, so a merge never re-reads a copy a concurrent round is rewriting.
# LEAD_STATE_LOCKED names a lock the caller already holds (fixloop.py around its own
# spawn.sh --respawn): flocking it again would wait on our own ancestor forever.
update_worker_state() {
  local slug="$1" filter="${2:?}"
  shift 2
  local file lock tmp
  file="$(state_file_for "$slug")"
  lock="${file}.lock"
  guard_state_write "$file" || return 1
  [[ -f "$file" && ! -L "$file" ]] || { echo "state missing: $file" >&2; return 1; }
  tmp="${file}.$$"
  (
    [[ "${LEAD_STATE_LOCKED:-}" == "$lock" ]] || flock -x 9 || exit 1
    jq "$@" "$filter" "$file" >"$tmp" && mv "$tmp" "$file" || { rm -f "$tmp"; exit 1; }
  ) 9>>"$lock"
}

validate_group() {
  [[ "$1" =~ ^[a-z0-9][a-z0-9_-]*$ && ${#1} -le 32 ]] || usage_die "invalid group (lowercase a-z0-9_-, max 32): $1"
}

watcher_name() { printf 'lw-%s' "$1"; }

# Address of the live completion watcher of a worker, name from `hc ls` and label from `hc get`
# (ls omits labels); empty if none.
watcher_pid_file() { printf '%s/watch-pid/%s.pid' "$(state_dir)" "$1"; }
done_marker_file() { printf '%s/done/%s.json' "$(state_dir)" "$1"; }

pid_start_ticks() {
  local pid="$1"
  [[ "$pid" =~ ^[0-9]+$ && -r "/proc/$pid/stat" ]] || return 1
  awk '{print $22}' "/proc/$pid/stat"
}

read_watcher_pid_file() {
  local slug="$1" file pid line stored ticks_now
  file="$(watcher_pid_file "$slug")"
  [[ -e "$file" ]] || return 1
  if [[ -L "$file" ]]; then
    echo "refuse: symlinked watcher PID file: $file" >&2
    return 1
  fi
  [[ -f "$file" ]] || return 1
  mapfile -t line <"$file"
  ((${#line[@]} == 0)) && return 1
  ((${#line[@]} > 2)) && { echo "refuse: malformed watcher PID file: $file" >&2; return 1; }
  pid="${line[0]}"
  [[ "$pid" =~ ^[0-9]+$ ]] || { echo "refuse: invalid PID in $file" >&2; return 1; }
  if (( pid < 2 || pid == $$ )); then
    echo "refuse: unsafe watcher PID $pid in $file" >&2
    return 1
  fi
  stored="${line[1]:-}"
  stored="${stored%%[[:space:]]*}"
  if [[ -n "$stored" ]]; then
    if ! ticks_now="$(pid_start_ticks "$pid" 2>/dev/null || true)" || [[ -z "$ticks_now" || "$ticks_now" != "$stored" ]]; then
      echo "refuse: PID $pid start time mismatch (reuse?) for $slug" >&2
      return 1
    fi
  fi
  printf '%s' "$pid"
}

watcher_pid() {
  read_watcher_pid_file "$1"
}

watch_py_cmdline_ok() {
  local pid="$1" slug="$2"
  local -a argv=()
  local py="" i
  [[ "$pid" =~ ^[0-9]+$ && -r "/proc/$pid/cmdline" ]] || return 1
  mapfile -d '' -t argv <"/proc/$pid/cmdline" 2>/dev/null || return 1
  ((${#argv[@]} < 4)) && return 1
  py="${argv[0]##*/}"
  [[ "$py" == python || "$py" == python3 ]] || return 1
  for ((i = 0; i < ${#argv[@]}; i++)); do
    [[ "${argv[i]}" == "$LEAD_WATCH_PY" ]] || continue
    (( i + 2 < ${#argv[@]} )) || return 1
    [[ "${argv[i + 1]}" == --slug && "${argv[i + 2]}" == "$slug" ]] || return 1
    return 0
  done
  return 1
}

stop_watcher_pid() {
  local slug="$1" pid file rc=0
  file="$(watcher_pid_file "$slug")"
  if [[ ! -e "$file" ]]; then
    return 0
  fi
  if [[ -L "$file" ]]; then
    echo "refuse: symlinked watcher PID file: $file" >&2
    return 1
  fi
  if ! pid="$(read_watcher_pid_file "$slug" 2>/dev/null || true)" || [[ -z "${pid:-}" ]]; then
    guard_state_write "$file" || return 1
    rm -f "$file"
    return 0
  fi
  if watch_py_cmdline_ok "$pid" "$slug"; then
    guard_state_write "$file" || return 1
    kill "$pid" 2>/dev/null || rc=$?
    for _ in 1 2 3 4 5; do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.2
    done
    rm -f "$file"
  else
    echo "refuse: PID $pid is not watch.py for ${slug}" >&2
    rc=1
  fi
  return "$rc"
}

watcher_live_status() {
  local slug="$1" pid file hc_addr parts=()
  file="$(watcher_pid_file "$slug")"
  if [[ -f "$file" && ! -L "$file" ]] && pid="$(read_watcher_pid_file "$slug" 2>/dev/null || true)" && [[ -n "${pid:-}" ]]; then
    if kill -0 "$pid" 2>/dev/null && watch_py_cmdline_ok "$pid" "$slug"; then
      parts+=("pid:$pid")
    else
      parts+=("stale-pid")
    fi
  fi
  if hc_addr="$(watcher_terminal "$slug" 2>/dev/null || true)" && [[ -n "${hc_addr:-}" ]]; then
    parts+=("hc:$hc_addr")
  fi
  if ((${#parts[@]} == 0)); then
    echo "—"
  else
    (IFS=','; printf '%s' "${parts[*]}")
  fi
}

watcher_terminal() {
  local slug="$1" inventory address info
  inventory="$(hc ls)" || return 2
  address="$(jq -r --arg n "$(watcher_name "$slug")" '[.terminals[] | select(.name == $n and .state == "live")] | .[0].address // empty' <<<"$inventory")"
  [[ -n "$address" ]] || return 0
  info="$(hc get "$address")" || return 2
  jq -e --arg s "$slug" '.labels["dotfiles.watcher"] == $s' <<<"$info" >/dev/null && printf '%s' "$address"
  return 0
}

# stop_watcher SLUG: stop a worker's completion watcher for good: its PID file (stop_watcher_pid)
# and its hidden hc terminal lw-<slug> (kill, wait, rm). Used by close.sh and spawn.sh --respawn.
stop_watcher() {
  local slug="$1" watcher
  stop_watcher_pid "$slug" || true
  watcher="$(watcher_terminal "$slug" || true)"
  if [[ -n "$watcher" ]]; then
    hc kill "$watcher" >/dev/null 2>&1 || true
    hc wait "$watcher" --timeout 15 >/dev/null 2>&1 || true
    hc rm "$watcher" >/dev/null 2>&1 || true
  fi
}

feed_leadkey() {
  local k="${1:-default}"
  k="${k,,}"
  k="${k//[^a-z0-9_-]/_}"
  printf '%s' "$k"
}

feed_terminal_name() {
  local leadkey name prefix=feed- max=32
  leadkey="$(feed_leadkey "$1")"
  name="${prefix}${leadkey}"
  if ((${#name} > max)); then
    name="${prefix}${leadkey:0:$((max - ${#prefix}))}"
  fi
  printf '%s' "$name"
}

feed_terminal_live() {
  local name="$1" terminals
  terminals="$(hc ls)" || return 2
  jq -e --arg n "$name" '.terminals | any(.name == $n and .state == "live")' <<<"$terminals" >/dev/null
}

ensure_feed() {
  local lead="${1:-}" lead_cwd="${2:-}"
  [[ "$lead" =~ $LOCAL_TERMINAL_RE ]] || return 0
  local name leadkey feed_sh hc_dir bash_bin launch launch_prefix out cwd space ovis_ws herdr_tab
  local -a label_args
  name="$(feed_terminal_name "$lead")"
  if feed_terminal_live "$name"; then
    return 0
  fi
  leadkey="$(feed_leadkey "$lead")"
  feed_sh="$_LEAD_SCRIPT_DIR/feed.sh"
  hc_dir="$(dirname "$(command -v hc)")"
  bash_bin="$(command -v bash)"
  launch_prefix=""
  if [[ -n "${WORKTREE_WATCHERS_DIR:-}" ]]; then
    printf -v launch_prefix 'WORKTREE_WATCHERS_DIR=%q ' "$WORKTREE_WATCHERS_DIR"
  fi
  printf -v launch '%sPATH=%q:$PATH exec %q %q --lead %q' "$launch_prefix" "$hc_dir" "$bash_bin" "$feed_sh" "$lead"
  label_args=(--label "dotfiles.feed=$leadkey")
  if lead_info="$(hc get "$lead" 2>/dev/null)"; then
    space="$(jq -r '.labels["herdr.space"] // empty' <<<"$lead_info")"
    if [[ -n "$space" ]]; then
      herdr_tab="${space}:feed-${leadkey}"
      label_args+=(--label "herdr.space=$space" --label "herdr.tab=$herdr_tab")
      label_args+=(--label "ovis.tab=feed" --label "ovis.pane=${name}")
      ovis_ws="$(jq -r '.labels["ovis.workspace"] // empty' <<<"$lead_info")"
      [[ -n "$ovis_ws" ]] && label_args+=(--label "ovis.workspace=$ovis_ws")
    else
      echo "feed terminal ${name} is hidden (lead has no herdr space); attach with: hc attach ${name}" >&2
    fi
  else
    echo "WARN: ensure_feed: hc get ${lead} failed" >&2
    return 0
  fi
  cwd="${lead_cwd:-$HOME}"
  [[ -n "$cwd" ]] || cwd="$HOME"
  if ! out="$(hc run --bg --no-parent --rm --name "$name" --cwd "$cwd" "${label_args[@]}" "$launch" 2>&1)"; then
    echo "WARN: ensure_feed: failed to start feed: ${out}" >&2
  fi
  return 0
}

# --- Inbox: append-only per-worker event log (JSONL) plus per-lead "seen" cursors. ---
inbox_dir() { printf '%s/inbox' "$(state_dir)"; }
inbox_file() { printf '%s/%s.jsonl' "$(inbox_dir)" "$1"; }
inbox_seen_dir() { printf '%s/inbox-seen' "$(state_dir)"; }
lead_key() { local k="${HC_TERMINAL_ID:-default}"; printf '%s' "${k//[^A-Za-z0-9_.-]/_}"; }

# inbox_append SLUG KIND SUMMARY [SHA]: one validated v1 event via events.py (the only inbox writer).
# Lead/group/next and git counts come from the worker state file; invalid input lands in inbox/_rejected.jsonl.
inbox_append() {
  local slug="$1" kind="$2" summary="$3" sha="${4:-}"
  local -a args=(emit --slug "$slug" --kind "$kind" --summary "$summary")
  [[ -z "$sha" ]] || args+=(--sha "$sha")
  python3 "$_LEAD_SCRIPT_DIR/../lib/events.py" "${args[@]}"
}

# adopt_workers LEAD CWD: after a lead restart (new $HC_TERMINAL_ID), re-point workers that an earlier
# lead chat in the same cwd registered, when that terminal is gone or no longer a live Pi chat.
# Never takes a worker from a live Pi lead or from another machine. Carries the /inbox cursor over.
adopt_workers() {
  local lead="$1" cwd="$2" dir want f slug old old_cwd info rc seen_dir old_seen new_seen n
  [[ "$lead" =~ $LOCAL_TERMINAL_RE && -n "$cwd" ]] || return 0
  dir="$(state_dir)"
  [[ -d "$dir" ]] || return 0
  guard_state_write "$dir" || return 1
  want="$(realpath -m -- "$cwd")"
  seen_dir="$(inbox_seen_dir)"
  for f in "$dir"/*.json; do
    [[ -f "$f" && ! -L "$f" ]] || continue
    slug="$(jq -r '.slug // empty' "$f" 2>/dev/null)" || continue
    (validate_slug "$slug") >/dev/null 2>&1 || continue
    old="$(jq -r '.lead.terminal // empty' "$f")"
    old_cwd="$(jq -r '.lead.cwd // empty' "$f")"
    [[ -n "$old_cwd" && "$old" != "$lead" ]] || continue
    [[ "$(realpath -m -- "$old_cwd")" == "$want" ]] || continue
    if [[ -n "$old" ]]; then
      [[ "$old" =~ $LOCAL_TERMINAL_RE ]] || continue
      info="$(hc get "$old" 2>/dev/null)" && rc=0 || rc=$?
      if (( rc == 0 )); then
        jq -e '.state == "live" and (.status.app // "") == "pi"' <<<"$info" >/dev/null 2>&1 && continue
      elif (( rc != 3 )); then
        continue # hc could not answer: never guess
      fi
    fi
    update_worker_state "$slug" \
      '.lead.terminal = $lead | .adoptedFrom = (((.adoptedFrom // []) + (if $old == "" then [] else [$old] end)) | unique)' \
      --arg lead "$lead" --arg old "$old" || continue
    old_seen="$seen_dir/$(HC_TERMINAL_ID="$old" lead_key).json"
    new_seen="$seen_dir/$(HC_TERMINAL_ID="$lead" lead_key).json"
    if [[ -n "$old" && -f "$old_seen" && ! -L "$old_seen" ]]; then
      n="$(jq -r --arg s "$slug" '.[$s] // 0 | if type == "number" and . >= 0 then floor else 0 end' "$old_seen" 2>/dev/null || echo 0)"
      if [[ "$n" =~ ^[0-9]+$ && "$n" -gt 0 ]]; then
        mkdir -p "$seen_dir"
        (
          flock 9
          cur="{}"
          [[ -f "$new_seen" ]] && cur="$(jq -c 'if type == "object" then . else {} end' "$new_seen" 2>/dev/null || echo '{}')"
          jq -c --arg s "$slug" --argjson n "$n" '.[$s] = ([(.[$s] // 0), $n] | max)' <<<"$cur" >"$new_seen.$$" && mv "$new_seen.$$" "$new_seen"
        ) 9>"$seen_dir/.lock"
      fi
    fi
    echo "adopted: ${slug} (from ${old:-no lead})"
  done
}

# Remove per-worker inbox/status state; only the exact computed paths under the state dir.
clean_slug_state() {
  local slug="$1" dir seen tmp f
  validate_slug "$slug"
  dir="$(state_dir)"
  guard_state_write "$dir" || return 1
  rm -f -- "$(inbox_file "$slug")" "$dir/status/$slug.json" "$dir/notified/$slug.json" "$dir/hold/$slug"
  seen="$(inbox_seen_dir)"
  guard_state_write "$seen" || return 1
  if [[ -d "$seen" && ! -L "$seen" ]]; then
    for f in "$seen"/*.json; do
      [[ -f "$f" && ! -L "$f" ]] || continue
      tmp="$f.$$"
      if jq --arg s "$slug" 'del(.[$s])' "$f" >"$tmp" 2>/dev/null; then mv "$tmp" "$f"; else rm -f "$tmp"; fi
    done
  fi
}
