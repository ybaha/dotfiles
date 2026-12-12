#!/usr/bin/env bash
# Open URL in a new background tab of the front Brave window on the Mac; wait for it to load; print its TAB_ID.
# Usage: open.sh URL [--wait SECONDS (default 20)]
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
URL="${1:?usage: open.sh URL [--wait S]}"; WAIT=20; [[ "${2:-}" == --wait ]] && WAIT="${3:?}"
[[ "$URL" =~ ^https?:// ]] || die "URL must start with http:// or https://"
"${SSH[@]}" "$MAC" osascript - "$URL" "$WAIT" <<AS
on run argv
  tell application "$APP"
    set t to make new tab at end of tabs of window 1 with properties {URL:(item 1 of argv)}
    set i to 0
    repeat while (loading of t) and i < ((item 2 of argv) as integer) * 4
      delay 0.25
      set i to i + 1
    end repeat
    return id of t as text
  end tell
end run
AS
