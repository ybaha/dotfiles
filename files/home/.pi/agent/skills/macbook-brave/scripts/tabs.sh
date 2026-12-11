#!/usr/bin/env bash
# List Brave tabs on the Mac: one line per tab, "TAB_ID<TAB>TITLE<TAB>URL". Front window first.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
"${SSH[@]}" "$MAC" osascript - <<AS
set out to ""
set TB to character id 9
set NL to character id 10
tell application "$APP"
  repeat with w in windows
    repeat with t in tabs of w
      set out to out & (id of t as text) & TB & (title of t) & TB & (URL of t) & NL
    end repeat
  end repeat
end tell
return out
AS
