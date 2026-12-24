"""Built-in StatCan source ingest adapters and their construction hook."""

from __future__ import annotations

from canadian_buildings.config.models import (
    CsvZipFederalSource,
    FederalSource,
    GpkgZipFederalSource,
)
from canadian_buildings.ingest.adapters import SourceAdapter
from canadian_buildings.ingest.errors import IngestConfigError

from .common import TABLES, statcan_table_name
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


__all__ = [
    "TABLES",
    "StatcanOdaAdapter",
    "StatcanOdbAdapter",
    "build_adapter",
    "statcan_table_name",
]
