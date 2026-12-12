#!/usr/bin/env bash
# Run JavaScript in a logged-in Brave tab on the Mac and print the result (any size; fetched in chunks).
# Usage: js.sh --tab ID|URL-SUBSTRING  FILE.js|-  [--out FILE] [--timeout SECONDS (default 120)]
# FILE is an async function BODY: use `await` freely and `return` a value (objects are JSON-encoded).
#   e.g.  return document.title
#   e.g.  const r = await fetch('/api/x', {credentials:'include'}); return await r.json()
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
TAB=""; SRC=""; OUT=""; TMO=120
while [[ $# -gt 0 ]]; do case "$1" in
  --tab) TAB="${2:?}"; shift 2 ;; --out) OUT="${2:?}"; shift 2 ;; --timeout) TMO="${2:?}"; shift 2 ;;
  -h|--help) sed -n 2,6p "$0" | sed 's/^# //'; exit 0 ;; *) SRC="$1"; shift ;; esac; done
[[ -n "$TAB" && -n "$SRC" ]] || die "need --tab ID|URL-SUBSTRING and a JS file (or - for stdin); see --help"
BODY="$( [[ "$SRC" == - ]] && cat || cat "$SRC" )"
ID="pi$(date +%s%N)"
# One AppleScript runner on the Mac: finds the tab (numeric id, else first URL containing the text), runs JS from a file.
RUNNER='on run argv
  set {tabKey, jsPath} to {item 1 of argv, item 2 of argv}
  set js to read POSIX file jsPath as «class utf8»
  tell application "'"$APP"'"
    repeat with w in windows
      repeat with t in tabs of w
        if ((id of t as text) is tabKey) or (URL of t contains tabKey) then return (execute t javascript js)
      end repeat
    end repeat
  end tell
  return "__PI_NO_TAB__"
end run'
REMOTE_DIR="/tmp/pi-brave"; "${SSH[@]}" "$MAC" "mkdir -p $REMOTE_DIR && chmod 700 $REMOTE_DIR"
run_js() { # $1 = JS source; prints result
  printf '%s' "$1" | "${SSH[@]}" "$MAC" "cat > $REMOTE_DIR/$ID.js"
  printf '%s' "$RUNNER" | "${SSH[@]}" "$MAC" "osascript - $(printf %q "$TAB") $REMOTE_DIR/$ID.js"
}
START="(function(){window.__pi=window.__pi||{};var id='$ID';window.__pi[id]={s:'run'};
function b64(str){var u=new TextEncoder().encode(str),o='';for(var i=0;i<u.length;i+=32768)o+=String.fromCharCode.apply(null,u.subarray(i,i+32768));return btoa(o)}
(async()=>{
$BODY
})().then(function(v){window.__pi[id]={s:'ok',v:b64((typeof v==='string')?v:JSON.stringify(v===undefined?null:v))}},
function(e){window.__pi[id]={s:'err',v:b64(String((e&&e.stack)||e))}});return 'started'})()"
r="$(run_js "$START")"
[[ "$r" == __PI_NO_TAB__ ]] && die "no tab matches '$TAB'; list tabs with tabs.sh"
[[ "$r" == started ]] || die "could not start script in tab (Brave: View > Developer > Allow JavaScript from Apple Events must be on): $r"
deadline=$(( $(date +%s) + TMO ))
while :; do
  st="$(run_js "(function(){var r=(window.__pi||{})['$ID'];return !r||r.s==='run'?'run':r.s+' '+r.v.length})()")"
  [[ "$st" != run ]] && break
  (( $(date +%s) < deadline )) || die "timed out after ${TMO}s (script still running in the tab)"
  sleep 1
done
read -r status len <<<"$st"
tmp="$(mktemp)"; off=0; CH=400000
while (( off < len )); do
  run_js "(function(){return window.__pi['$ID'].v.slice($off,$((off+CH)))})()" >>"$tmp"
  # osascript appends a newline per call; strip it so chunks join exactly
  truncate -s -1 "$tmp"; off=$((off+CH))
done
run_js "(function(){delete window.__pi['$ID'];return ''})()" >/dev/null || true
"${SSH[@]}" "$MAC" "rm -f $REMOTE_DIR/$ID.js" || true
# Results travel base64-encoded (UTF-8 safe across chunk boundaries); decode here.
dec="$(mktemp)"; base64 -d "$tmp" >"$dec"; mv "$dec" "$tmp"
if [[ "$status" == err ]]; then echo "error: script threw: $(cat "$tmp")" >&2; rm -f "$tmp"; exit 1; fi
if [[ -n "$OUT" ]]; then mv "$tmp" "$OUT"; echo "ok: $(wc -c <"$OUT") bytes → $OUT"; else cat "$tmp"; echo; rm -f "$tmp"; fi
