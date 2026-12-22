"""Deterministic StatCan archive builders for offline adapter tests.

The GeoPackage bytes are a real SQLite database with a real GeoPackage header
and ISO WKB, assembled with stdlib ``struct`` only. The fixtures must not be
produced by the same library that parses them, so this module never imports
``shapely``.
"""

from __future__ import annotations

import sqlite3
import struct
import tempfile
import zipfile
from collections.abc import Mapping, Sequence
from io import BytesIO
from pathlib import Path
from typing import Any, Final

ODB_ATTRIBUTE_COLUMNS: Final = (
    "id",
    "source_id",
    "source",
    "dataset",
    "csduid",
    "csdname",
    "prov_terr",
    "name",
    "type",
    "address",
    "year_built",
    "units",
    "floors",
    "sq_ft",
    "height",
)

# ISO WKB type codes: 1000 marks a Z geometry, 6 is MultiPolygon and 3 Polygon.
_WKB_MULTIPOLYGON_Z: Final = 1006
_WKB_POLYGON_Z: Final = 1003
_WKB_POINT: Final = 1
_GPKG_ENVELOPE_BYTES: Final[dict[int, int]] = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}


def wkb_multipolygon_z(ring: Sequence[tuple[float, float, float]]) -> bytes:
    """Return ISO WKB for one 3D ring wrapped in a MultiPolygon."""
    points = b"".join(struct.pack("<ddd", x, y, z) for x, y, z in ring)
    polygon = struct.pack("<BII", 1, _WKB_POLYGON_Z, 1) + struct.pack("<I", len(ring)) + points
    return struct.pack("<BI", 1, _WKB_MULTIPOLYGON_Z) + struct.pack("<I", 1) + polygon


def wkb_polygon_z(ring: Sequence[tuple[float, float, float]]) -> bytes:
    """Return ISO WKB for one bare 3D Polygon (no MultiPolygon wrapper)."""
    points = b"".join(struct.pack("<ddd", x, y, z) for x, y, z in ring)
    return struct.pack("<BII", 1, _WKB_POLYGON_Z, 1) + struct.pack("<I", len(ring)) + points


def wkb_rectangle(
    min_x: float,
    min_y: float,
    max_x: float,
    max_y: float,
    *,
    z: float = 0.0,
) -> bytes:
    """Return ISO WKB for a closed 3D rectangle."""
    ring = [
        (min_x, min_y, z),
        (max_x, min_y, z),
        (max_x, max_y, z),
        (min_x, max_y, z),
        (min_x, min_y, z),
    ]
    return wkb_multipolygon_z(ring)


def wkb_point(x: float, y: float) -> bytes:
    """Return ISO WKB for a 2D point (used to prove non-polygons are rejected)."""
    return struct.pack("<BIdd", 1, _WKB_POINT, x, y)


def gpkg_blob(
    wkb: bytes,
    *,
    envelope: int = 0,
    srs_id: int = 3347,
    empty: bool = False,
    version: int = 0,
    extended: bool = False,
) -> bytes:
    """Return a GeoPackage geometry BLOB wrapping ``wkb``."""
    flags = 0x01  # little-endian
    flags |= (envelope & 0x07) << 1
    if empty:
        flags |= 0x10
    if extended:
        flags |= 0x20
    envelope_bytes = b"\x00" * _GPKG_ENVELOPE_BYTES[envelope]
    payload = b"" if empty else wkb
    return b"GP" + bytes([version, flags]) + struct.pack("<i", srs_id) + envelope_bytes + payload


def gpkg_bytes(
    rows: Sequence[Mapping[str, Any]],
    *,
    crs_id: int = 3347,
    organization: str = "EPSG",
    extra_feature_table: bool = False,
    columns: Sequence[str] = ODB_ATTRIBUTE_COLUMNS,
) -> bytes:
    """Return a GeoPackage with one feature table and one geometry column.

    Each row may carry a ``geom_blob``; without one a distinct rectangle is
    generated so every row has a valid, comparable geometry. A row with an
    explicit ``geom_blob=None`` stores a real SQL ``NULL``.
    """
    with tempfile.TemporaryDirectory(prefix="statcan-archives-") as tmp:
        path = Path(tmp) / "layer.gpkg"
        connection = sqlite3.connect(path)
        try:
            _create_gpkg(
                connection,
                rows,
                crs_id=crs_id,
                organization=organization,
                extra_feature_table=extra_feature_table,
                columns=columns,
            )
        finally:
            connection.close()
        return path.read_bytes()


def zip_bytes(members: Mapping[str, bytes]) -> bytes:
    """Return an in-memory zip with exactly ``members``."""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def odb_zip(
    rows: Sequence[Mapping[str, Any]],
    *,
    name: str = "ODB_v3_ON_1.gpkg",
    **kwargs: Any,
) -> bytes:
    """Return a StatCan-shaped ODB shard zip containing one GeoPackage."""
    return zip_bytes({name: gpkg_bytes(rows, **kwargs)})


def oda_zip(
    csv_text: str,
    *,
    name: str = "ODA_ON_v1.csv",
    sidecar: bool = True,
) -> bytes:
    """Return a StatCan-shaped ODA zip, optionally with the CP1252 sidecar."""
    members = {name: csv_text.encode("utf-8")}
    if sidecar:
        members["Data_Sources.csv"] = "provider\nFAKE\n".encode("cp1252")
    return zip_bytes(members)


def _create_gpkg(
    connection: sqlite3.Connection,
    rows: Sequence[Mapping[str, Any]],
    *,
    crs_id: int,
    organization: str,
    extra_feature_table: bool,
    columns: Sequence[str],
) -> None:
    connection.execute(
        "CREATE TABLE gpkg_spatial_ref_sys ("
        "srs_name TEXT NOT NULL, srs_id INTEGER PRIMARY KEY, "
        "organization TEXT NOT NULL, organization_coordsys_id INTEGER NOT NULL, "
        "definition TEXT NOT NULL, description TEXT)"
    )
    connection.executemany(
        "INSERT INTO gpkg_spatial_ref_sys VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("Undefined cartesian SRS", -1, "NONE", -1, "undefined", None),
            ("Undefined geographic SRS", 0, "NONE", 0, "undefined", None),
            (f"{organization}:{crs_id}", crs_id, organization, crs_id, "undefined", None),
        ],
    )
    connection.execute(
        "CREATE TABLE gpkg_contents ("
        "table_name TEXT PRIMARY KEY, data_type TEXT NOT NULL, identifier TEXT UNIQUE, "
        "description TEXT DEFAULT '', "
        "last_change DATETIME NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')), "
        "min_x DOUBLE, min_y DOUBLE, max_x DOUBLE, max_y DOUBLE, srs_id INTEGER)"
    )
    connection.execute(
        "CREATE TABLE gpkg_geometry_columns ("
        "table_name TEXT NOT NULL, column_name TEXT NOT NULL, "
        "geometry_type_name TEXT NOT NULL, srs_id INTEGER NOT NULL, "
        "z TINYINT NOT NULL, m TINYINT NOT NULL, "
        "CONSTRAINT pk_geom_cols PRIMARY KEY (table_name, column_name))"
    )

    _create_feature_table(connection, "features", columns)
    _register_feature_table(connection, "features", crs_id)
    for index, row in enumerate(rows):
        if "geom_blob" in row:
            blob = row["geom_blob"]
        else:
            blob = gpkg_blob(
                wkb_rectangle(index, index, index + 1, index + 1),
                srs_id=crs_id,
            )
        _insert_feature(connection, "features", index + 1, row, blob, columns)

    if extra_feature_table:
        _create_feature_table(connection, "extra", columns)
        _register_feature_table(connection, "extra", crs_id)
        first = rows[0] if rows else {}
        _insert_feature(
            connection,
            "extra",
            1,
            first,
            gpkg_blob(wkb_rectangle(0, 0, 1, 1)),
            columns,
        )
    connection.commit()


def _create_feature_table(
    connection: sqlite3.Connection,
    table: str,
    columns: Sequence[str],
) -> None:
    attributes = ", ".join(f'"{column}" TEXT' for column in columns)
    connection.execute(f'CREATE TABLE "{table}" (fid INTEGER PRIMARY KEY, {attributes}, geom BLOB)')


def _register_feature_table(connection: sqlite3.Connection, table: str, crs_id: int) -> None:
    connection.execute(
        "INSERT INTO gpkg_contents (table_name, data_type, identifier, srs_id) "
        "VALUES (?, 'features', ?, ?)",
        (table, table, crs_id),
    )
    connection.execute(
        "INSERT INTO gpkg_geometry_columns VALUES (?, 'geom', 'MULTIPOLYGON', ?, 1, 0)",
        (table, crs_id),
    )


def _insert_feature(
    connection: sqlite3.Connection,
    table: str,
    fid: int,
    row: Mapping[str, Any],
    blob: bytes | None,
    columns: Sequence[str],
) -> None:
    quoted = ", ".join(f'"{column}"' for column in columns)
    placeholders = ", ".join("?" for _ in range(len(columns) + 2))
    values = [fid, *(row.get(column) for column in columns), blob]
    connection.execute(
        f'INSERT INTO "{table}" (fid, {quoted}, geom) VALUES ({placeholders})',
        values,
    )
