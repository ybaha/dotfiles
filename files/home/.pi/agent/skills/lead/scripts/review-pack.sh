#!/usr/bin/env bash
# Build one review package for a worker's diff: SLUG [--since SHA].
exec python3 "$(dirname "${BASH_SOURCE[0]}")/../lib/review.py" "$@"
