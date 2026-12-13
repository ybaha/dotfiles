#!/usr/bin/env bash
# Verify a worker's worktree before trusting its "done": SLUG [--timeout SEC] [--bg].
exec python3 "$(dirname "${BASH_SOURCE[0]}")/../lib/verify.py" "$@"
