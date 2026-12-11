# Sourced by the macbook-brave scripts. Host and browser are overridable for another Mac/browser.
MAC="${MACBOOK_HOST:-yusufs-macbook-air-m1}"
APP="${MACBOOK_BROWSER:-Brave Browser}"
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=8)
die() { echo "error: $*" >&2; exit 2; }
