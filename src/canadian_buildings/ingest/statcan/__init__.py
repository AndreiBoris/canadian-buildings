"""Built-in StatCan source ingest adapters and their registration hook."""

from __future__ import annotations

from canadian_buildings.config.models import (
    CsvZipFederalSource,
    FederalSource,
    GpkgZipFederalSource,
    IngestionConfig,
)
from canadian_buildings.ingest.adapters import SourceAdapter
from canadian_buildings.ingest.errors import IngestConfigError
from canadian_buildings.ingest.registry import register_adapter, registered_adapters

from .common import TABLES, configured_csduids, statcan_table_name
from .oda import StatcanOdaAdapter
from .odb import StatcanOdbAdapter


def build_adapter(source: FederalSource, csduids: frozenset[str]) -> SourceAdapter:
    """Return the built-in adapter for one configured federal source."""
    # Validate the table mapping first: a new federal source in the YAML must
    # add an explicit raw table instead of inheriting a same-format adapter.
    statcan_table_name(source)
    if isinstance(source, CsvZipFederalSource):
        return StatcanOdaAdapter(source, csduids)
    if isinstance(source, GpkgZipFederalSource):
        return StatcanOdbAdapter(source, csduids)
    raise IngestConfigError(f"unsupported federal adapter for {source.source_id!r}")


def register_statcan_adapters(config: IngestionConfig) -> None:
    """Register every configured federal adapter exactly once.

    Mirrors the municipal hook: re-registering an unchanged source is a no-op,
    a changed source config fails closed, and nothing is registered until every
    federal source validates.
    """
    csduids = configured_csduids(config)
    existing = registered_adapters()
    pending: list[SourceAdapter] = []
    for source in config.federal_sources:
        adapter = build_adapter(source, csduids)
        current = existing.get(source.source_id)
        if current is None:
            pending.append(adapter)
            continue
        if (
            type(current) is type(adapter)
            and getattr(current, "source", None) == source
            and getattr(current, "csduids", None) == csduids
        ):
            continue
        raise IngestConfigError(
            f"adapter for {source.source_id!r} is already registered with different configuration"
        )

    # Register only after every federal source validates, so a conflict on a
    # later source cannot leave the process registry partially mutated.
    for adapter in pending:
        register_adapter(adapter)


__all__ = [
    "TABLES",
    "StatcanOdaAdapter",
    "StatcanOdbAdapter",
    "build_adapter",
    "register_statcan_adapters",
    "statcan_table_name",
]
