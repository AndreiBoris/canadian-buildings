"""ODB GeoPackage geometry decoding and WKT serialization."""

from __future__ import annotations

import struct

import pytest
import shapely
from shapely import wkt as shapely_wkt
from tests.ingest.statcan_archives import (
    gpkg_blob,
    wkb_multipolygon_z,
    wkb_point,
    wkb_polygon_z,
    wkb_rectangle,
)

from canadian_buildings.ingest.errors import SourceFormatError
from canadian_buildings.ingest.statcan.geometry import wkt_from_geojson, wkt_from_gpkg_blob

WKB = wkb_rectangle(-79.2, 43.5, -79.19, 43.51, z=12.5)


@pytest.mark.parametrize("envelope", [0, 1, 2, 3, 4])
def test_every_envelope_indicator_is_skipped(envelope: int) -> None:
    parsed = wkt_from_gpkg_blob(gpkg_blob(WKB, envelope=envelope))

    assert parsed is not None
    geometry = shapely_wkt.loads(parsed)
    assert geometry.geom_type == "MultiPolygon"
    assert geometry.has_z
    assert shapely.get_coordinates(geometry, include_z=True)[0][2] == 12.5


def test_sql_null_is_none() -> None:
    assert wkt_from_gpkg_blob(None) is None


def test_empty_flag_is_none() -> None:
    assert wkt_from_gpkg_blob(gpkg_blob(WKB, empty=True)) is None


def test_empty_geojson_geometry_is_none() -> None:
    assert wkt_from_geojson({"type": "Polygon", "coordinates": []}) is None


def test_short_blob_is_rejected() -> None:
    with pytest.raises(SourceFormatError, match="GP header"):
        wkt_from_gpkg_blob(b"GP")


def test_missing_magic_is_rejected() -> None:
    with pytest.raises(SourceFormatError, match="GP header"):
        wkt_from_gpkg_blob(b"XX" + bytes(6) + WKB)


def test_version_is_validated() -> None:
    with pytest.raises(SourceFormatError, match="version 1"):
        wkt_from_gpkg_blob(gpkg_blob(WKB, version=1))


def test_extended_geometry_is_rejected() -> None:
    with pytest.raises(SourceFormatError, match="extended"):
        wkt_from_gpkg_blob(gpkg_blob(WKB, extended=True))


def test_invalid_envelope_indicator_is_rejected() -> None:
    # Envelope codes 5-7 are reserved; the header must not guess a payload offset.
    blob = b"GP" + bytes([0, 0x01 | (5 << 1)]) + struct.pack("<i", 3347) + WKB

    with pytest.raises(SourceFormatError, match="envelope indicator 5"):
        wkt_from_gpkg_blob(blob)


def test_polygon_is_wrapped_in_a_multipolygon() -> None:
    ring = [(0.0, 0.0, 1.0), (1.0, 0.0, 1.0), (1.0, 1.0, 1.0), (0.0, 0.0, 1.0)]

    parsed = wkt_from_gpkg_blob(gpkg_blob(wkb_polygon_z(ring)))

    assert parsed is not None
    assert shapely_wkt.loads(parsed).geom_type == "MultiPolygon"


def test_2d_geojson_is_promoted_to_z() -> None:
    geometry = {
        "type": "Polygon",
        "coordinates": [[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 0.0]]],
    }

    parsed = wkt_from_geojson(geometry)

    assert parsed is not None
    assert parsed.startswith("MULTIPOLYGON Z")
    parsed_geometry = shapely_wkt.loads(parsed)
    assert parsed_geometry.has_z
    assert {
        coordinate[2] for coordinate in shapely.get_coordinates(parsed_geometry, include_z=True)
    } == {0.0}


def test_non_polygonal_geometry_is_rejected() -> None:
    with pytest.raises(SourceFormatError, match="expected a polygonal"):
        wkt_from_gpkg_blob(gpkg_blob(wkb_point(1.0, 2.0)))


def test_unreadable_wkb_is_rejected() -> None:
    with pytest.raises(SourceFormatError, match="unreadable GeoPackage geometry"):
        wkt_from_gpkg_blob(gpkg_blob(b"not-wkb"))


def test_invalid_geojson_is_rejected() -> None:
    with pytest.raises(SourceFormatError, match="unreadable GeoJSON geometry"):
        wkt_from_geojson({"type": "NotAGeometry"})


def test_coordinate_precision_is_preserved() -> None:
    wkb = wkb_multipolygon_z(
        [
            (-79.123456789, 43.987654321, 1.5),
            (-79.1, 43.9, 1.5),
            (-79.0, 44.0, 1.5),
            (-79.123456789, 43.987654321, 1.5),
        ]
    )

    parsed = wkt_from_gpkg_blob(gpkg_blob(wkb))

    assert parsed is not None
    coordinates = shapely.get_coordinates(shapely_wkt.loads(parsed), include_z=True)
    assert coordinates[0][0] == -79.123456789
    assert coordinates[0][1] == 43.987654321
    assert coordinates[0][2] == 1.5
