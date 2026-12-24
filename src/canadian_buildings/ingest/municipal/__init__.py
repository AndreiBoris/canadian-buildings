"""Built-in municipal source ingest adapters and their registration hook."""

from __future__ import annotations

from canadian_buildings.config.models import ArcgisCity, City, CkanCity, IngestionConfig
from canadian_buildings.ingest.adapters import SourceAdapter
from canadian_buildings.ingest.errors import IngestConfigError
from canadian_buildings.ingest.registry import register_adapter, registered_adapters

from .arcgis import ArcgisGeoJsonAdapter
from .ckan import CkanStaticCsvAdapter
from .common import municipal_table_name


def build_adapter(city: City) -> SourceAdapter:
    """Return the built-in adapter for one configured city."""
    if isinstance(city, CkanCity):
        return CkanStaticCsvAdapter(city)
    if isinstance(city, ArcgisCity):
        return ArcgisGeoJsonAdapter(city)
    raise IngestConfigError(f"unsupported municipal adapter for {city.source_id!r}")


def register_builtin_adapters(config: IngestionConfig) -> None:
    """Register every enabled municipal adapter exactly once.

    Re-registering the same built-in with an unchanged city config is a no-op.
    A different adapter or a changed city config for an occupied ``source_id``
    fails closed so a stale adapter cannot survive a config change.
    """
    existing = registered_adapters()
    pending: list[SourceAdapter] = []
    for city in config.cities:
        if not city.enabled:
            continue
        adapter = build_adapter(city)
        current = existing.get(city.source_id)
        if current is None:
            pending.append(adapter)
            continue
        if type(current) is type(adapter) and getattr(current, "city", None) == city:
            continue
        raise IngestConfigError(
            f"adapter for {city.source_id!r} is already registered with different configuration"
        )

    # Register only after every enabled city validates, so a conflict on a
    # later city cannot leave the process registry partially mutated.
    for adapter in pending:
        register_adapter(adapter)


__all__ = [
    "ArcgisGeoJsonAdapter",
    "CkanStaticCsvAdapter",
    "build_adapter",
    "municipal_table_name",
    "register_builtin_adapters",
]
