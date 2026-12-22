"""Shared naming for municipal raw tables."""

from __future__ import annotations

from canadian_buildings.config.models import ArcgisCity, CkanCity


def municipal_table_name(city: ArcgisCity | CkanCity) -> str:
    """Return the raw Iceberg table name for one configured city."""
    return f"{city.city_slug}_permits_raw"
