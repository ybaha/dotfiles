#!/usr/bin/env python3
# Moved to ../lib/where.py; this shim keeps the old path working for CLI callers (an import of it is refused).
import os, sys
if __name__ != "__main__": raise ImportError("scripts/where.py moved to lib/where.py; put lib/ on sys.path")
os.execv(sys.executable, [sys.executable, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "lib", "where.py"), *sys.argv[1:]])
