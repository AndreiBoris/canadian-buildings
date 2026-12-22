"""ODB GeoPackage geometry decoding to WKT text.

A GeoPackage stores geometry as an 8-byte header followed by WKB. Reading the
archive needs only stdlib ``sqlite3``; ``shapely`` does the WKB -> WKT step, so
the GDAL stack stays out of the image (see ``docs/roadmap.md`` §12). The WKT is
always ``MULTIPOLYGON Z``: ODB v3 ships 3D footprints, and a 2D input (the
offline GeoJSON fixture) is promoted with ``z = 0`` rather than rejected.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

import shapely
from shapely.geometry import MultiPolygon, shape

from canadian_buildings.ingest.errors import SourceFormatError

_GPKG_MAGIC: Final = b"GP"
_GPKG_VERSION: Final = 0
_GPKG_HEADER_BYTES: Final = 8
_GPKG_EMPTY_FLAG: Final = 0x10
_GPKG_EXTENDED_FLAG: Final = 0x20
_ENVELOPE_BYTES: Final[dict[int, int]] = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}


def wkt_from_gpkg_blob(blob: bytes | None) -> str | None:
    """Return ``MULTIPOLYGON Z`` WKT for a GeoPackage geometry BLOB.

    ``None`` in, ``None`` out: SQL ``NULL`` and the GPKG empty flag both mean
    the feature has no geometry. The raw layer keeps that as a null
    ``geom_wkt`` instead of inventing a footprint.
    """
    if blob is None:
        return None
    if len(blob) < _GPKG_HEADER_BYTES or blob[:2] != _GPKG_MAGIC:
        raise SourceFormatError("GeoPackage geometry is missing the GP header")
    if blob[2] != _GPKG_VERSION:
        raise SourceFormatError(f"unsupported GeoPackage geometry version {blob[2]}")

    flags = blob[3]
    if flags & _GPKG_EXTENDED_FLAG:
        raise SourceFormatError("extended GeoPackage geometry is not supported")
    if flags & _GPKG_EMPTY_FLAG:
        return None

    envelope = (flags >> 1) & 0x07
    try:
        offset = _GPKG_HEADER_BYTES + _ENVELOPE_BYTES[envelope]
    except KeyError:
        raise SourceFormatError(f"invalid GeoPackage envelope indicator {envelope}") from None

    try:
        geometry = shapely.from_wkb(blob[offset:])
    except Exception as exc:
        raise SourceFormatError(f"unreadable GeoPackage geometry: {type(exc).__name__}") from None
    return _multipolygon_z_wkt(geometry)


def wkt_from_geojson(geometry: Mapping[str, Any] | None) -> str | None:
    """Return ``MULTIPOLYGON Z`` WKT for a GeoJSON geometry (offline fixtures)."""
    if geometry is None:
        return None
    try:
        parsed = shape(geometry)
    except Exception as exc:
        raise SourceFormatError(f"unreadable GeoJSON geometry: {type(exc).__name__}") from None
    return _multipolygon_z_wkt(parsed)


def _multipolygon_z_wkt(geometry: Any) -> str | None:
    """Coerce a polygonal geometry to a 3D MultiPolygon and serialize it."""
    if geometry.is_empty:
        return None
    if geometry.geom_type == "Polygon":
        geometry = MultiPolygon([geometry])
    elif geometry.geom_type != "MultiPolygon":
        raise SourceFormatError(f"expected a polygonal ODB geometry, got {geometry.geom_type}")
    return shapely.to_wkt(
        shapely.force_3d(geometry),
        rounding_precision=-1,
        trim=True,
        output_dimension=3,
    )
