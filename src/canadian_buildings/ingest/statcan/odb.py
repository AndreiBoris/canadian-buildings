"""StatCan ODB v3 (Ontario) source ingest adapter.

ODB ships as three zipped GeoPackages. A GeoPackage is a SQLite database, so
the archive is read with stdlib ``sqlite3`` and only the geometry BLOB is
decoded (by ``shapely``) into ``geom_wkt``. Attribute columns keep their names
and values verbatim; the GeoPackage row id (``fid``) and the binary ``geom``
column are the only omissions, and ``geom_wkt`` is appended last.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import zipfile
import zlib
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from canadian_buildings.config.fixtures import fixture_path
from canadian_buildings.config.models import FederalSource, GpkgZipFederalSource
from canadian_buildings.ingest.adapters import AdapterBatch, AdapterContext, SourceSpec
from canadian_buildings.ingest.errors import IngestConfigError, SourceFormatError
from canadian_buildings.ingest.landing import LandingCache, LandingObject

from .common import GPKG_ROW_ID, archive_member, csduid_text, quote_identifier, statcan_table_name
from .geometry import wkt_from_geojson, wkt_from_gpkg_blob

_GPKG_SUFFIX = ".gpkg"


class StatcanOdbAdapter:
    """Read Ontario ODB footprint rows filtered to the active csduids."""

    def __init__(self, source: FederalSource, csduids: frozenset[str]) -> None:
        if not isinstance(source, GpkgZipFederalSource):
            raise IngestConfigError(
                f"ODB adapter requires a gpkg_zip source; got {source.archive_format!r}"
            )
        self.source = source
        self.csduids = csduids

    def registration_identity(self) -> tuple[object, ...]:
        """Return the source config that must not change while this source is live."""
        return (type(self), self.source)

    def registration_key(self) -> tuple[object, ...]:
        """Return the full registration key, including the enabled-city filter."""
        return (*self.registration_identity(), self.csduids)

    def spec(self) -> SourceSpec:
        """Return the source identity and raw target table."""
        return SourceSpec(
            source_id=self.source.source_id,
            source_url=self.source.landing_url,
            table_name=statcan_table_name(self.source),
            city=None,
            uses_landing=True,
        )

    def batches(self, context: AdapterContext) -> Iterable[AdapterBatch]:
        """Yield one batch per Ontario shard, in configured order."""
        if context.offline:
            path = fixture_path(self.source.source_id, fixtures_root=context.fixtures_root)
            return [AdapterBatch(source_url=self.source.landing_url, rows=self._fixture_rows(path))]

        if context.landing is None:
            raise IngestConfigError(
                f"live ODB adapter for {self.source.source_id!r} requires a landing cache"
            )
        # Fetch every shard before yielding rows so a bad shard fails before any
        # earlier shard is extracted and partially written.
        landings = [
            (url, context.landing.fetch(self.source.source_id, url))
            for url in self.source.download_urls
        ]
        return [
            AdapterBatch(source_url=url, rows=self._archive_rows(context.landing, landing))
            for url, landing in landings
        ]

    def _archive_rows(
        self,
        cache: LandingCache,
        landing: LandingObject,
    ) -> Iterator[dict[str, Any]]:
        with tempfile.TemporaryDirectory(prefix="canadian-buildings-gpkg-") as tmp:
            gpkg = Path(tmp) / "layer.gpkg"
            with cache.open(landing) as handle:
                member = archive_member(handle, _GPKG_SUFFIX)
                try:
                    with (
                        zipfile.ZipFile(handle) as archive,
                        archive.open(member) as raw,
                        gpkg.open("wb") as sink,
                    ):
                        # Stream into our own temp file; never let the archive
                        # name a destination path.
                        shutil.copyfileobj(raw, sink)
                except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
                    raise SourceFormatError(
                        f"unreadable ODB archive: {type(exc).__name__}"
                    ) from None
            # sqlite3 needs a filesystem path, so decode only after the landing
            # spool is closed and the member is fully extracted.
            yield from self._gpkg_rows(gpkg)

    def _gpkg_rows(self, path: Path) -> Iterator[dict[str, Any]]:
        yield from read_gpkg_rows(path, self.source, self.csduids)

    def _fixture_rows(self, path: Path) -> Iterator[dict[str, Any]]:
        yield from read_geojson_rows(path, self.source, self.csduids)


def read_gpkg_rows(
    path: Path,
    source: GpkgZipFederalSource,
    csduids: frozenset[str],
) -> Iterator[dict[str, Any]]:
    """Yield csduid-filtered ODB rows from one extracted GeoPackage."""
    try:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise SourceFormatError(f"unreadable GeoPackage database: {type(exc).__name__}") from None
    try:
        table, geometry_column = _feature_table(connection, source)
        columns = _attribute_columns(
            connection,
            table,
            geometry_column,
            source.primary_key,
        )
        if "csduid" not in columns:
            raise SourceFormatError(f"{source.source_id!r} feature table is missing csduid")
        projection = ", ".join(quote_identifier(column) for column in columns)
        cursor = connection.execute(
            f"SELECT {projection}, {quote_identifier(geometry_column)} "
            f"FROM {quote_identifier(table)}"
        )
        description = cursor.description
        if description is None:
            raise SourceFormatError(f"{source.source_id!r} feature table is not readable")
        names = [str(column[0]) for column in description]
        for row in cursor:
            values = dict(zip(names, row, strict=True))
            blob = values.pop(geometry_column)
            if csduid_text(values.get("csduid")) not in csduids:
                continue
            if blob is not None and not isinstance(blob, bytes):
                raise SourceFormatError(f"{source.source_id!r} geometry column is not a BLOB")
            values["geom_wkt"] = wkt_from_gpkg_blob(blob)
            yield values
    except sqlite3.Error as exc:
        raise SourceFormatError(f"unreadable GeoPackage database: {type(exc).__name__}") from None
    finally:
        connection.close()


def read_geojson_rows(
    path: Path,
    source: GpkgZipFederalSource,
    csduids: frozenset[str],
) -> Iterator[dict[str, Any]]:
    """Yield csduid-filtered ODB rows from the offline GeoJSON fixture."""
    if not path.is_file():
        raise SourceFormatError(f"missing ODB fixture {path.name}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise SourceFormatError(f"unreadable ODB fixture: {type(exc).__name__}") from None
    if not isinstance(data, dict) or data.get("type") != "FeatureCollection":
        raise SourceFormatError("ODB fixture must be a GeoJSON FeatureCollection")
    features = data.get("features")
    if not isinstance(features, list):
        raise SourceFormatError("ODB fixture must contain a features list")
    for feature in features:
        properties = feature.get("properties") if isinstance(feature, dict) else None
        if not isinstance(properties, dict):
            raise SourceFormatError("ODB fixture feature is missing properties")
        values: dict[str, Any] = {
            str(key): value for key, value in properties.items() if key != GPKG_ROW_ID
        }
        if "csduid" not in values:
            raise SourceFormatError(f"{source.source_id!r} fixture feature is missing csduid")
        if csduid_text(values["csduid"]) not in csduids:
            continue
        geometry = feature.get("geometry")
        if geometry is not None and not isinstance(geometry, Mapping):
            raise SourceFormatError(
                f"{source.source_id!r} fixture feature has a malformed geometry"
            )
        values["geom_wkt"] = wkt_from_geojson(geometry)
        yield values


def _feature_table(
    connection: sqlite3.Connection,
    source: GpkgZipFederalSource,
) -> tuple[str, str]:
    """Return the single feature table and its geometry column.

    GeoPackages can hold several layers, and a wrong layer would silently load
    the wrong schema, so exactly one feature table is required and its declared
    CRS must match the configured ``crs``.
    """
    rows = connection.execute(
        """
        SELECT c.table_name, g.column_name, s.organization, s.organization_coordsys_id
        FROM gpkg_contents AS c
        JOIN gpkg_geometry_columns AS g ON g.table_name = c.table_name
        JOIN gpkg_spatial_ref_sys AS s ON s.srs_id = g.srs_id
        WHERE c.data_type = 'features'
        """
    ).fetchall()
    if len(rows) != 1:
        raise SourceFormatError(
            f"{source.source_id!r} archive must contain exactly one feature table; "
            f"found {len(rows)}"
        )
    table_name, column_name, organization, coordsys_id = rows[0]
    expected_org, _, expected_code = source.crs.partition(":")
    if str(organization).upper() != expected_org.upper() or str(coordsys_id) != expected_code:
        raise SourceFormatError(
            f"{source.source_id!r} archive CRS is {organization}:{coordsys_id}; "
            f"expected {source.crs}"
        )
    return str(table_name), str(column_name)


def _attribute_columns(
    connection: sqlite3.Connection,
    table: str,
    geometry_column: str,
    primary_key: str,
) -> list[str]:
    """Return the attribute columns, excluding the geometry and GPKG row id."""
    columns: list[str] = []
    for _, name, declared_type, _, _, pk in connection.execute(
        f"PRAGMA table_info({quote_identifier(table)})"
    ):
        if name == geometry_column:
            continue
        # ``fid`` is GeoPackage's INTEGER PRIMARY KEY alias, not a StatCan
        # attribute. Never drop the configured primary key even if a shard
        # declares it as an integer.
        if pk and str(declared_type).upper() == "INTEGER" and name != primary_key:
            continue
        columns.append(str(name))
    return columns
