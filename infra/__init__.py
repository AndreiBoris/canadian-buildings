"""Admin-only local infrastructure tooling.

Nothing under ``src/canadian_buildings/`` may import this package. The project
uses ``[tool.uv] package = false``, so ``src/`` is not installed; make the
runtime package importable for ``python -m infra...`` entry points.
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))
