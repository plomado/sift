#!/usr/bin/env python3
"""Entry point for the reusable, local-only, content-isolated 250-file Sift benchmark harness."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.bench.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
