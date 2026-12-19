"""Resolution of live versus fixture execution mode."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from canadian_buildings.config import use_fixtures

type DataMode = Literal["live", "fixtures"]


def resolve_data_mode(
    *,
    offline: bool,
    environ: Mapping[str, str] | None = None,
) -> DataMode:
    """Return the effective mode for a run.

    ``--offline`` short-circuits ``USE_FIXTURES`` parsing so it overrides
    ``USE_FIXTURES=false`` and cannot be broken by an invalid ambient value.
    """
    if offline:
        return "fixtures"
    return "fixtures" if use_fixtures(environ) else "live"
