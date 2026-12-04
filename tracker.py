#!/usr/bin/env python3
"""Backward-compatible CLI wrapper delegating to `src.main` (HackSearch v2.0)."""

from __future__ import annotations

import sys

from src.main import main

if __name__ == "__main__":
    argv = sys.argv[1:]
    if "--discover" not in argv and "--refresh" not in argv:
        argv = ["--discover", *argv]
    raise SystemExit(main(argv))
