#!/usr/bin/env python3
"""Run nx2flow-posters straight from a checkout (no pip install needed).

Requires Python 3.10+ and Pillow (``python -m pip install Pillow``).
"""

from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_SRC = os.path.join(_HERE, "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from nx2flow_posters.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
