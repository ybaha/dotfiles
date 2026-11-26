# Shared helpers for lead worktree scripts.
# shellcheck shell=bash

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
    count=$((count + 1))
  done < <(git -C "$1" status --porcelain)
  echo "$count"
}

has_uncommitted_non_herdr() { [[ "$(count_dirty_excluding_herdr "$1")" -gt 0 ]]; }

is_branch_merged_into_base() {
  git -C "$1" merge-base --is-ancestor "worktree/${2}" "$3"
}

write_worker_state() {
  local slug="$1" terminal="$2" wt="$3" base="$4" repo="$5" lead="$6" lead_cwd="$7"
  local dir tmp
  dir="$(state_dir)"
  mkdir -p "$dir"
  tmp="${dir}/.${slug}.json.$$"
  jq -n --arg slug "$slug" --arg terminal "$terminal" --arg wt "$wt" \
    --arg base "$base" --arg repo "$repo" --arg lead "$lead" --arg cwd "$lead_cwd" \
    --arg at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    '{slug:$slug, terminal:$terminal, worktreePath:$wt, base:$base, repoRoot:$repo,
      space:$slug, spawnedAt:$at, lead:{terminal:$lead, cwd:$cwd}}' >"$tmp"
  mv "$tmp" "${dir}/${slug}.json"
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
  local slug="$1" file pid line ticks stored ticks_now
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
  pid="${line[0]%%[[:space:]]*}"
  [[ -n "$pid" && "$pid" =~ ^[0-9]+$ ]] || { echo "refuse: invalid PID in $file" >&2; return 1; }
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
  local py="" i seen_slug=0 seen_py=0
  [[ "$pid" =~ ^[0-9]+$ && -r "/proc/$pid/cmdline" ]] || return 1
  mapfile -d '' -t argv <"/proc/$pid/cmdline" 2>/dev/null || return 1
  ((${#argv[@]} < 3)) && return 1
  py="${argv[0]##*/}"
  [[ "$py" == python || "$py" == python3 ]] || return 1
  for ((i = 0; i < ${#argv[@]}; i++)); do
    if [[ "${argv[i]}" == "$LEAD_WATCH_PY" ]]; then
      seen_py=1
    fi
    if [[ "${argv[i]}" == --slug ]]; then
      (( i + 1 < ${#argv[@]} )) || return 1
      [[ "${argv[i + 1]}" == "$slug" ]] || return 1
      seen_slug=1
    fi
  done
  [[ "$seen_py" == 1 && "$seen_slug" == 1 ]]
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
    rm -f "$file"
    return 0
  fi
  if watch_py_cmdline_ok "$pid" "$slug"; then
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
