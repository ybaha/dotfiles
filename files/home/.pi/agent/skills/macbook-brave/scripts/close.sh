#!/usr/bin/env bash
# Close one Brave tab on the Mac by TAB_ID (only tabs you opened yourself with open.sh).
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
ID="${1:?usage: close.sh TAB_ID}"; [[ "$ID" =~ ^[0-9]+$ ]] || die "TAB_ID must be a number from open.sh/tabs.sh"
"${SSH[@]}" "$MAC" osascript - "$ID" <<AS
on run argv
  tell application "$APP"
    repeat with w in windows
      repeat with t in tabs of w
        if (id of t as text) is (item 1 of argv) then
          close t
          return "closed"
        end if
      end repeat
    end repeat
  end tell
  return "no such tab"
end run
AS
