"""Brampton and Kitchener ArcGIS REST GeoJSON adapters.

The adapter performs one full snapshot per run using OID keyset pagination.
Rows are flat: portal properties keep their exact names and any GeoJSON
geometry is serialized to WKT under ``native_geom`` so dlt cannot create
``properties__*`` or ``geometry__*`` child tables.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping
from typing import Any
from urllib.parse import urlencode

import httpx

from canadian_buildings.config.fixtures import fixture_path
from canadian_buildings.config.models import ArcgisCity
from canadian_buildings.ingest.adapters import AdapterBatch, AdapterContext, SourceSpec
from canadian_buildings.ingest.errors import IngestConfigError, IngestError
from canadian_buildings.ingest.http import safe_url

from .common import municipal_table_name


class ArcgisGeoJsonAdapter:
    """Read one ArcGIS FeatureServer/MapServer layer into flat raw rows."""

    def __init__(self, city: ArcgisCity) -> None:
        self.city = city

    def registration_identity(self) -> tuple[object, ...]:
        """Return the config that must not change while this source is live."""
        return (type(self), self.city)

    def registration_key(self) -> tuple[object, ...]:
        """Return the full registration key, including derived filters."""
        return self.registration_identity()

    def spec(self) -> SourceSpec:
        """Return the source identity and raw target table."""
        return SourceSpec(
            source_id=self.city.source_id,
            source_url=self.city.endpoint.layer_url,
            table_name=municipal_table_name(self.city),
            city=self.city.city_slug,
            uses_landing=False,
        )

    def batches(self, context: AdapterContext) -> Iterable[AdapterBatch]:
        """Yield the configured layer as one batch of flat rows."""
        if context.offline:
            return [
                AdapterBatch(
                    source_url=context.spec.source_url,
                    rows=self._fixture_rows(context),
                )
            ]

        return [
            AdapterBatch(
                source_url=context.spec.source_url,
                rows=self._live_rows(context),
            )
        ]

    def _fixture_rows(self, context: AdapterContext) -> Iterator[dict[str, Any]]:
        path = fixture_path(context.spec.source_id, fixtures_root=context.fixtures_root)

        def rows() -> Iterator[dict[str, Any]]:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise IngestError(
                    f"failed to read GeoJSON fixture for {context.spec.source_id!r}: "
                    f"{type(exc).__name__}"
                ) from None
            if (
                not isinstance(data, dict)
                or data.get("type") != "FeatureCollection"
                or not isinstance(data.get("features"), list)
            ):
                raise IngestError(
                    f"GeoJSON fixture for {context.spec.source_id!r} is not a FeatureCollection"
                )
            last_oid: int | None = None
            for feature in data["features"]:
                row, last_oid = _row_from_feature(
                    feature,
                    oid_field=self.city.pagination.oid_field,
                    last_oid=last_oid,
                    source_id=context.spec.source_id,
                )
                yield row

        return rows()

    def _live_rows(self, context: AdapterContext) -> Iterator[dict[str, Any]]:
        if context.http is None:
            raise IngestConfigError(
                f"live ArcGIS adapter for {self.city.source_id!r} requires http"
            )
        if self.city.pagination.mode != "oid_keyset_snapshot":
            raise IngestConfigError(
                f"unsupported pagination mode {self.city.pagination.mode!r} "
                f"for {self.city.source_id!r}"
            )

        oid_field = self.city.pagination.oid_field
        last_oid: int | None = None
        while True:
            where = "1=1" if last_oid is None else f"{oid_field} > {last_oid}"
            query = urlencode(
                {
                    "where": where,
                    "outFields": "*",
                    "returnGeometry": "true",
                    "outSR": self.city.endpoint.out_sr,
                    "f": self.city.endpoint.response_format,
                    "orderByFields": f"{oid_field} ASC",
                    "resultRecordCount": self.city.pagination.max_record_count,
                }
            )
            url = f"{self.city.endpoint.layer_url}/query?{query}"
            response = context.http.request(
                url,
                pacing_interval_ms=self.city.pagination.interval_ms,
            )
            payload = _json_payload(response, source_id=self.city.source_id)
            error = payload.get("error")
            if error is not None:
                code = error.get("code") if isinstance(error, Mapping) else None
                raise IngestError(
                    f"ArcGIS query failed for {self.city.source_id!r} at "
                    f"{safe_url(self.city.endpoint.layer_url)}: code {code}"
                )

            features = payload.get("features")
            if not isinstance(features, list):
                raise IngestError(
                    f"ArcGIS response for {self.city.source_id!r} has no feature list"
                )
            exceeded = _exceeded_transfer_limit(payload)
            if exceeded and not features:
                raise IngestError(
                    f"ArcGIS response for {self.city.source_id!r} reports more pages "
                    "but returned no features"
                )
            if not features:
                return

            for feature in features:
                row, last_oid = _row_from_feature(
                    feature,
                    oid_field=oid_field,
                    last_oid=last_oid,
                    source_id=self.city.source_id,
                )
                yield row

            # Some portals omit ``exceededTransferLimit`` on GeoJSON responses.
            # A full page therefore still implies another page; only a short or
            # empty trailing page proves the snapshot is complete.
            if not exceeded and len(features) < self.city.pagination.max_record_count:
                return


def _json_payload(response: httpx.Response, *, source_id: str) -> dict[str, Any]:
    try:
        payload = response.json()
    except ValueError:
        raise IngestError(f"ArcGIS query returned invalid JSON for {source_id!r}") from None
    if not isinstance(payload, dict):
        raise IngestError(f"ArcGIS query returned a non-object payload for {source_id!r}")
    return payload


def _exceeded_transfer_limit(payload: Mapping[str, Any]) -> bool:
    properties = payload.get("properties")
    nested = properties.get("exceededTransferLimit") if isinstance(properties, Mapping) else None
    return bool(payload.get("exceededTransferLimit") or nested)


def _row_from_feature(
    feature: Any,
    *,
    oid_field: str,
    last_oid: int | None,
    source_id: str,
) -> tuple[dict[str, Any], int]:
    if not isinstance(feature, Mapping):
        raise IngestError(f"ArcGIS feature for {source_id!r} is not an object")
    properties = feature.get("properties")
    row = dict(properties) if isinstance(properties, Mapping) else {}

    oid = row.get(oid_field)
    if isinstance(oid, bool) or not isinstance(oid, int):
        raise IngestError(f"ArcGIS feature for {source_id!r} is missing integer {oid_field}")
    if last_oid is not None and oid <= last_oid:
        raise IngestError(f"ArcGIS feature for {source_id!r} has non-increasing {oid_field}")

    geometry = feature.get("geometry")
    if geometry is not None:
        row["native_geom"] = _geometry_wkt(geometry, source_id=source_id)
    return row, oid


def _geometry_wkt(geometry: Any, *, source_id: str) -> str:
    if not isinstance(geometry, Mapping):
        raise IngestError(f"malformed GeoJSON geometry for {source_id!r}")
    geometry_type = geometry.get("type")
    coordinates = geometry.get("coordinates")
    if not isinstance(geometry_type, str):
        raise IngestError(f"malformed GeoJSON geometry for {source_id!r}")

    if geometry_type == "Point":
        position = _position(coordinates, source_id=source_id)
        return f"POINT{_dimension_prefix(len(position))} ({' '.join(position)})"

    if geometry_type == "MultiPoint":
        points = _positions(coordinates, source_id=source_id)
        dimension = _consistent_dimension(points, source_id=source_id)
        body = ", ".join(f"({' '.join(point)})" for point in points)
        return f"MULTIPOINT{_dimension_prefix(dimension)} ({body})"

    if geometry_type == "LineString":
        line, dimension = _line(coordinates, source_id=source_id)
        return f"LINESTRING{_dimension_prefix(dimension)} ({_line_body(line)})"

    if geometry_type == "MultiLineString":
        lines = _lines(coordinates, source_id=source_id)
        dimension = _consistent_line_dimension(lines, source_id=source_id)
        body = ", ".join(f"({_line_body(line)})" for line in lines)
        return f"MULTILINESTRING{_dimension_prefix(dimension)} ({body})"

    if geometry_type == "Polygon":
        rings, dimension = _rings(coordinates, source_id=source_id)
        return f"POLYGON{_dimension_prefix(dimension)} ({_rings_body(rings)})"

    if geometry_type == "MultiPolygon":
        polygons = _polygons(coordinates, source_id=source_id)
        dimension = _consistent_polygon_dimension(polygons, source_id=source_id)
        body = ", ".join(f"({_rings_body(rings)})" for rings, _ in polygons)
        return f"MULTIPOLYGON{_dimension_prefix(dimension)} ({body})"

    raise IngestError(f"unsupported GeoJSON geometry type {geometry_type!r} for {source_id!r}")


def _number(value: Any, *, source_id: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise IngestError(f"malformed GeoJSON coordinate for {source_id!r}")
    if isinstance(value, int):
        return str(value)
    if value != value or value in (float("inf"), float("-inf")):
        raise IngestError(f"malformed GeoJSON coordinate for {source_id!r}")
    return repr(float(value))


def _position(value: Any, *, source_id: str) -> list[str]:
    if not isinstance(value, (list, tuple)) or len(value) not in (2, 3, 4):
        raise IngestError(f"malformed GeoJSON position for {source_id!r}")
    return [_number(item, source_id=source_id) for item in value]


def _positions(value: Any, *, source_id: str) -> list[list[str]]:
    if not isinstance(value, (list, tuple)) or not value:
        raise IngestError(f"malformed GeoJSON coordinates for {source_id!r}")
    return [_position(item, source_id=source_id) for item in value]


def _line(value: Any, *, source_id: str) -> tuple[list[list[str]], int]:
    positions = _positions(value, source_id=source_id)
    return positions, _consistent_dimension(positions, source_id=source_id)


def _lines(value: Any, *, source_id: str) -> list[list[list[str]]]:
    if not isinstance(value, (list, tuple)) or not value:
        raise IngestError(f"malformed GeoJSON coordinates for {source_id!r}")
    return [_line(item, source_id=source_id)[0] for item in value]


def _rings(value: Any, *, source_id: str) -> tuple[list[list[list[str]]], int]:
    rings = _lines(value, source_id=source_id)
    return rings, _consistent_line_dimension(rings, source_id=source_id)


def _polygons(
    value: Any,
    *,
    source_id: str,
) -> list[tuple[list[list[list[str]]], int]]:
    if not isinstance(value, (list, tuple)) or not value:
        raise IngestError(f"malformed GeoJSON coordinates for {source_id!r}")
    return [_rings(item, source_id=source_id) for item in value]


def _consistent_dimension(positions: list[list[str]], *, source_id: str) -> int:
    dimension = len(positions[0])
    if any(len(position) != dimension for position in positions):
        raise IngestError(f"inconsistent GeoJSON coordinate dimensions for {source_id!r}")
    return dimension


def _consistent_line_dimension(
    lines: list[list[list[str]]],
    *,
    source_id: str,
) -> int:
    dimension = len(lines[0][0])
    for line in lines:
        if _consistent_dimension(line, source_id=source_id) != dimension:
            raise IngestError(f"inconsistent GeoJSON coordinate dimensions for {source_id!r}")
    return dimension


def _consistent_polygon_dimension(
    polygons: list[tuple[list[list[list[str]]], int]],
    *,
    source_id: str,
) -> int:
    dimension = polygons[0][1]
    if any(polygon_dimension != dimension for _, polygon_dimension in polygons):
        raise IngestError(f"inconsistent GeoJSON coordinate dimensions for {source_id!r}")
    return dimension


def _dimension_prefix(dimension: int) -> str:
    if dimension == 2:
        return ""
    if dimension == 3:
        return " Z"
    return " ZM"


def _line_body(line: list[list[str]]) -> str:
    return ", ".join(" ".join(position) for position in line)


def _rings_body(rings: list[list[list[str]]]) -> str:
    return ", ".join(f"({_line_body(ring)})" for ring in rings)
