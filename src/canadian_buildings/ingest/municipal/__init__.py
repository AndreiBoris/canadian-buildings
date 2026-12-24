"""Built-in municipal source ingest adapters and their construction hook."""

from __future__ import annotations

from canadian_buildings.config.models import ArcgisCity, City, CkanCity
from canadian_buildings.ingest.adapters import SourceAdapter
from canadian_buildings.ingest.errors import IngestConfigError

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


__all__ = [
    "ArcgisGeoJsonAdapter",
    "CkanStaticCsvAdapter",
    "build_adapter",
    "municipal_table_name",
]
