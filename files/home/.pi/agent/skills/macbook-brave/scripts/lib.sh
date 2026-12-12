# Sourced by the macbook-brave scripts. Host and browser are overridable for another Mac/browser.
# Host lives outside the public repo: $MACBOOK_HOST or ~/.config/macbook-brave/host (one line).
MAC="${MACBOOK_HOST:-$(head -n1 "${XDG_CONFIG_HOME:-$HOME/.config}/macbook-brave/host" 2>/dev/null)}"
[ -n "$MAC" ] || { echo "macbook-brave: set MACBOOK_HOST or write the Mac's tailnet name to ~/.config/macbook-brave/host" >&2; exit 2; }
APP="${MACBOOK_BROWSER:-Brave Browser}"
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=8)
die() { echo "error: $*" >&2; exit 2; }
