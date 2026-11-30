"""Make the development tooling importable for tests."""

from __future__ import annotations

import sys
from pathlib import Path

DEVELOPMENT_ROOT = Path(__file__).resolve().parents[2] / "development"
if str(DEVELOPMENT_ROOT) not in sys.path:
    sys.path.insert(0, str(DEVELOPMENT_ROOT))
