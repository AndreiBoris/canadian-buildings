"""Declarative construction of the built-in municipal and federal adapter set."""

from __future__ import annotations

from canadian_buildings.config.models import IngestionConfig
from canadian_buildings.ingest.adapters import SourceAdapter
from canadian_buildings.ingest.errors import IngestConfigError

from .municipal import build_adapter as build_municipal_adapter
from .statcan import build_adapter as build_statcan_adapter
from .statcan.common import configured_csduids


def build_builtin_adapters(config: IngestionConfig) -> dict[str, SourceAdapter]:
    """Return every enabled built-in adapter keyed by ``source_id``.

    Disabled cities and federal sources absent from the config are omitted, so
    the result is the desired registry state for ``sync_registry``.
    """
    desired: dict[str, SourceAdapter] = {}
    for city in config.cities:
        if not city.enabled:
            continue
        if city.source_id in desired:
            raise IngestConfigError(f"duplicate source_id: {city.source_id!r}")
        desired[city.source_id] = build_municipal_adapter(city)

    # The csduid filter is derived from enabled cities; no enabled city is a
    # configuration error rather than a successful zero-row federal run.
    csduids = configured_csduids(config)
    for source in config.federal_sources:
        if source.source_id in desired:
            raise IngestConfigError(f"duplicate source_id: {source.source_id!r}")
        desired[source.source_id] = build_statcan_adapter(source, csduids)
    return desired


__all__ = ["build_builtin_adapters"]
