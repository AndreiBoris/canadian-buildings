"""Brampton and Kitchener ArcGIS GeoJSON adapters: keyset pages and flat rows."""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from tests.ingest.fakes import FakeCatalog

from canadian_buildings.config import load_cities, load_http_defaults, load_ingestion_config
from canadian_buildings.config.models import ArcgisCity
from canadian_buildings.ingest.adapters import AdapterBatch, AdapterContext
from canadian_buildings.ingest.errors import IngestError
from canadian_buildings.ingest.http import HttpClient, http_policy
from canadian_buildings.ingest.iceberg_destination import (
    INGEST_NAMESPACE,
    build_raw_iceberg_destination,
)
from canadian_buildings.ingest.landing import LandingCache
from canadian_buildings.ingest.municipal.arcgis import ArcgisGeoJsonAdapter
from canadian_buildings.ingest.runner import run_sources
from canadian_buildings.lakehouse.settings import LakehouseSettings

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_ROOT = REPO_ROOT / "tests" / "fixtures"
FIXED_TIME = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
BATCH = "batch-fixed"


def _city(source_id: str) -> ArcgisCity:
    return next(
        city
        for city in load_cities()
        if isinstance(city, ArcgisCity) and city.source_id == source_id
    )


def _policy():
    return http_policy(
        load_http_defaults(),
        {"APP_USER_AGENT": "canadian-buildings-test/0.0.0"},
    )


def _client(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    sleep: Callable[[float], None] | None = None,
) -> HttpClient:
    return HttpClient(
        _policy(),
        transport=httpx.MockTransport(handler),
        sleep=sleep if sleep is not None else (lambda _: None),
        clock=lambda: 0.0,
    )


def _feature(
    oid: Any,
    *,
    properties: dict[str, Any] | None = None,
    geometry: Any = None,
) -> dict[str, Any]:
    values = {"OBJECTID": oid}
    if properties is not None:
        values.update(properties)
    return {"type": "Feature", "properties": values, "geometry": geometry}


def _page(
    features: list[dict[str, Any]],
    exceeded: Any = None,
    *,
    nested: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"type": "FeatureCollection", "features": features}
    if nested:
        payload["properties"] = {"exceededTransferLimit": exceeded}
    else:
        payload["exceededTransferLimit"] = exceeded
    return payload


def _point(lon: float = -79.2, lat: float = 43.5) -> dict[str, Any]:
    return {"type": "Point", "coordinates": [lon, lat]}


def _context(
    adapter: ArcgisGeoJsonAdapter,
    *,
    offline: bool,
    http: HttpClient | None,
) -> AdapterContext:
    return AdapterContext(
        spec=adapter.spec(),
        offline=offline,
        data_origin="synthetic" if offline else "real",
        batch_id=BATCH,
        ingested_at=FIXED_TIME,
        http=http,
        landing=None,
        fixtures_root=FIXTURES_ROOT,
    )


def _consume(batches: Iterable[AdapterBatch]) -> list[tuple[str, dict[str, Any]]]:
    rows: list[tuple[str, dict[str, Any]]] = []
    for batch in batches:
        for row in batch.rows:
            rows.append((batch.source_url, dict(row)))
    return rows


def _destination_factory(catalog: FakeCatalog):
    return lambda settings, namespace: build_raw_iceberg_destination(
        settings,
        namespace,
        catalog_factory=cast(Any, lambda _: catalog),
    )


def _forbid_landing(*args: Any, **kwargs: Any) -> LandingCache:
    raise AssertionError("ArcGIS must not construct a landing cache")


def test_arcgis_paginates_with_oid_keyset() -> None:
    city = _city("brampton_building_permits")
    adapter = ArcgisGeoJsonAdapter(city)
    requests: list[httpx.Request] = []
    pages = [
        _page(
            [
                _feature(
                    100001, properties={"ADDRESS": "123 FAKE ST", "GFA": "1000"}, geometry=_point()
                ),
                _feature(
                    100003,
                    properties={"ADDRESS": "456 SAMPLE AVE", "GFA": "1200"},
                    geometry=_point(),
                ),
            ],
            True,
        ),
        _page(
            [
                _feature(
                    100007,
                    properties={"ADDRESS": "789 EXAMPLE RD", "GFA": "900"},
                    geometry=_point(),
                )
            ],
            None,
        ),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=pages.pop(0))

    sleeps: list[float] = []
    client = _client(handler, sleep=sleeps.append)
    try:
        rows = _consume(list(adapter.batches(_context(adapter, offline=False, http=client))))
    finally:
        client.close()

    assert sleeps == [city.pagination.interval_ms / 1000.0]
    assert len(rows) == 3
    first = parse_qs(urlsplit(str(requests[0].url)).query)
    second = parse_qs(urlsplit(str(requests[1].url)).query)
    assert first["where"] == ["1=1"]
    assert first["orderByFields"] == ["OBJECTID ASC"]
    assert first["resultRecordCount"] == ["1000"]
    assert first["outFields"] == ["*"]
    assert first["returnGeometry"] == ["true"]
    assert first["outSR"] == ["4326"]
    assert first["f"] == ["geojson"]
    assert second["where"] == ["OBJECTID > 100003"]

    assert [row["OBJECTID"] for _, row in rows] == [100001, 100003, 100007]
    assert [row["GFA"] for _, row in rows] == ["1000", "1200", "900"]
    assert rows[0][1]["native_geom"] == "POINT (-79.2 43.5)"
    assert "properties" not in rows[0][1]
    assert "geometry" not in rows[0][1]


def test_arcgis_reads_nested_exceeded_transfer_limit() -> None:
    city = _city("kitchener_building_permits")
    adapter = ArcgisGeoJsonAdapter(city)
    requests: list[httpx.Request] = []
    pages = [
        _page([_feature(1, properties={"PERMITNO": "A"}, geometry=_point())], True, nested=True),
        _page([_feature(2, properties={"PERMITNO": "B"}, geometry=_point())], None, nested=True),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=pages.pop(0))

    sleeps: list[float] = []
    client = _client(handler, sleep=sleeps.append)
    try:
        rows = _consume(list(adapter.batches(_context(adapter, offline=False, http=client))))
    finally:
        client.close()

    assert sleeps == [city.pagination.interval_ms / 1000.0]
    assert len(requests) == 2
    assert [row["PERMITNO"] for _, row in rows] == ["A", "B"]


def test_arcgis_full_page_without_exceeded_flag_continues() -> None:
    city = copy.deepcopy(_city("brampton_building_permits"))
    city.pagination.max_record_count = 2
    adapter = ArcgisGeoJsonAdapter(city)
    requests: list[httpx.Request] = []
    first_page = _page(
        [
            _feature(1, properties={"ADDRESS": "1 FAKE ST"}, geometry=_point()),
            _feature(2, properties={"ADDRESS": "2 FAKE ST"}, geometry=_point()),
        ],
        None,
    )
    first_page.pop("exceededTransferLimit")
    pages = [
        first_page,
        _page([_feature(3, properties={"ADDRESS": "3 FAKE ST"}, geometry=_point())], None),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=pages.pop(0))

    client = _client(handler)
    try:
        rows = _consume(list(adapter.batches(_context(adapter, offline=False, http=client))))
    finally:
        client.close()

    assert len(requests) == 2
    assert [row["OBJECTID"] for _, row in rows] == [1, 2, 3]
    second = parse_qs(urlsplit(str(requests[1].url)).query)
    assert second["where"] == ["OBJECTID > 2"]


def test_arcgis_live_never_touches_landing(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    brampton = ArcgisGeoJsonAdapter(_city("brampton_building_permits"))
    kitchener = ArcgisGeoJsonAdapter(_city("kitchener_building_permits"))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_page([_feature(1, properties={"ADDRESS": "123 FAKE ST"}, geometry=_point())]),
        )

    catalog = FakeCatalog()

    summary = run_sources(
        [brampton, kitchener],
        config=load_ingestion_config(),
        settings=settings,
        mode="live",
        pipelines_dir=tmp_path / "pipelines",
        environ={"APP_USER_AGENT": "canadian-buildings-test/0.0.0"},
        destination_factory=_destination_factory(catalog),
        landing_factory=_forbid_landing,
        transport=httpx.MockTransport(handler),
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: BATCH,
        sleep=lambda _: None,
    )

    assert [result.status for result in summary.results] == ["succeeded", "succeeded"]
    assert set(catalog.tables) == {
        f"{INGEST_NAMESPACE}.brampton_permits_raw",
        f"{INGEST_NAMESPACE}.kitchener_permits_raw",
    }
    assert all("__" not in identifier for identifier in catalog.tables)


def test_arcgis_offline_uses_fixture_without_http_or_landing() -> None:
    for source_id in ("brampton_building_permits", "kitchener_building_permits"):
        adapter = ArcgisGeoJsonAdapter(_city(source_id))
        rows = _consume(list(adapter.batches(_context(adapter, offline=True, http=None))))

        assert len(rows) == 3
        assert rows[0][0] == adapter.spec().source_url
        assert str(rows[0][1]["native_geom"]).startswith("POINT ")
        assert "properties" not in rows[0][1]
        assert "geometry" not in rows[0][1]


def test_arcgis_error_payload_is_isolated(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    brampton = ArcgisGeoJsonAdapter(_city("brampton_building_permits"))
    kitchener = ArcgisGeoJsonAdapter(_city("kitchener_building_permits"))

    def handler(request: httpx.Request) -> httpx.Response:
        if "brampton" in request.url.host:
            return httpx.Response(
                200,
                json={"error": {"code": 400, "message": "provider detail"}},
            )
        return httpx.Response(
            200,
            json=_page([_feature(1, properties={"PERMITNO": "A"}, geometry=_point())]),
        )

    catalog = FakeCatalog()
    summary = run_sources(
        [brampton, kitchener],
        config=load_ingestion_config(),
        settings=settings,
        mode="live",
        pipelines_dir=tmp_path / "pipelines",
        environ={"APP_USER_AGENT": "canadian-buildings-test/0.0.0"},
        destination_factory=_destination_factory(catalog),
        landing_factory=_forbid_landing,
        transport=httpx.MockTransport(handler),
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: BATCH,
        sleep=lambda _: None,
    )

    assert [result.status for result in summary.results] == ["failed", "succeeded"]
    assert summary.results[0].error is not None
    assert "400" in summary.results[0].error
    assert "provider detail" not in summary.results[0].error
    assert set(catalog.tables) == {f"{INGEST_NAMESPACE}.kitchener_permits_raw"}


@pytest.mark.parametrize("oid", [None, "1", True])
def test_arcgis_missing_or_non_integer_oid_fails_closed(oid: Any) -> None:
    adapter = ArcgisGeoJsonAdapter(_city("brampton_building_permits"))
    client = _client(
        lambda request: httpx.Response(
            200,
            json=_page([_feature(oid, properties={"ADDRESS": "123 FAKE ST"}, geometry=_point())]),
        )
    )
    try:
        with pytest.raises(IngestError, match="missing integer OBJECTID"):
            _consume(list(adapter.batches(_context(adapter, offline=False, http=client))))
    finally:
        client.close()


def test_arcgis_non_increasing_oid_fails_closed() -> None:
    adapter = ArcgisGeoJsonAdapter(_city("brampton_building_permits"))
    client = _client(
        lambda request: httpx.Response(
            200,
            json=_page(
                [
                    _feature(2, properties={"ADDRESS": "2 FAKE ST"}, geometry=_point()),
                    _feature(1, properties={"ADDRESS": "1 FAKE ST"}, geometry=_point()),
                ]
            ),
        )
    )
    try:
        with pytest.raises(IngestError, match="non-increasing OBJECTID"):
            _consume(list(adapter.batches(_context(adapter, offline=False, http=client))))
    finally:
        client.close()


def test_arcgis_empty_page_with_exceeded_transfer_limit_fails_closed() -> None:
    adapter = ArcgisGeoJsonAdapter(_city("brampton_building_permits"))
    client = _client(lambda request: httpx.Response(200, json=_page([], True)))
    try:
        with pytest.raises(IngestError, match="returned no features"):
            _consume(list(adapter.batches(_context(adapter, offline=False, http=client))))
    finally:
        client.close()


def test_arcgis_null_geometry_is_omitted() -> None:
    adapter = ArcgisGeoJsonAdapter(_city("brampton_building_permits"))
    client = _client(
        lambda request: httpx.Response(
            200,
            json=_page([_feature(1, properties={"ADDRESS": "123 FAKE ST"}, geometry=None)]),
        )
    )
    try:
        rows = _consume(list(adapter.batches(_context(adapter, offline=False, http=client))))
    finally:
        client.close()

    assert "native_geom" not in rows[0][1]


def test_arcgis_null_properties_fails_closed() -> None:
    adapter = ArcgisGeoJsonAdapter(_city("brampton_building_permits"))
    client = _client(
        lambda request: httpx.Response(
            200,
            json=_page([{"type": "Feature", "properties": None, "geometry": None}]),
        )
    )
    try:
        with pytest.raises(IngestError, match="missing integer OBJECTID"):
            _consume(list(adapter.batches(_context(adapter, offline=False, http=client))))
    finally:
        client.close()


@pytest.mark.parametrize(
    ("geometry", "expected"),
    [
        ({"type": "Point", "coordinates": [1, 2, 3]}, "POINT Z (1 2 3)"),
        ({"type": "Point", "coordinates": [1, 2, 3, 4]}, "POINT ZM (1 2 3 4)"),
        (
            {"type": "MultiPoint", "coordinates": [[1, 2], [3, 4]]},
            "MULTIPOINT ((1 2), (3 4))",
        ),
        (
            {"type": "LineString", "coordinates": [[1, 2], [3, 4]]},
            "LINESTRING (1 2, 3 4)",
        ),
        (
            {
                "type": "MultiLineString",
                "coordinates": [[[1, 2], [3, 4]], [[5, 6], [7, 8]]],
            },
            "MULTILINESTRING ((1 2, 3 4), (5 6, 7 8))",
        ),
        (
            {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]},
            "POLYGON ((0 0, 1 0, 1 1, 0 0))",
        ),
        (
            {
                "type": "MultiPolygon",
                "coordinates": [[[[0, 0], [1, 0], [1, 1], [0, 0]]]],
            },
            "MULTIPOLYGON (((0 0, 1 0, 1 1, 0 0)))",
        ),
    ],
)
def test_arcgis_serializes_standard_geojson_geometries(
    geometry: dict[str, Any],
    expected: str,
) -> None:
    adapter = ArcgisGeoJsonAdapter(_city("brampton_building_permits"))
    client = _client(
        lambda request: httpx.Response(
            200,
            json=_page([_feature(1, properties={"ADDRESS": "123 FAKE ST"}, geometry=geometry)]),
        )
    )
    try:
        rows = _consume(list(adapter.batches(_context(adapter, offline=False, http=client))))
    finally:
        client.close()

    assert rows[0][1]["native_geom"] == expected


def test_arcgis_intra_run_page_drift_commits_cleanly(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    adapter = ArcgisGeoJsonAdapter(_city("brampton_building_permits"))
    pages = [
        _page(
            [_feature(1, properties={"A": "a1"}, geometry=None)],
            True,
        ),
        _page(
            [_feature(2, properties={"A": "a2", "B": "b2"}, geometry=_point())],
            None,
        ),
    ]
    catalog = FakeCatalog()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=pages.pop(0))

    summary = run_sources(
        [adapter],
        config=load_ingestion_config(),
        settings=settings,
        mode="live",
        pipelines_dir=tmp_path / "pipelines",
        environ={"APP_USER_AGENT": "canadian-buildings-test/0.0.0"},
        destination_factory=_destination_factory(catalog),
        landing_factory=_forbid_landing,
        transport=httpx.MockTransport(handler),
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: BATCH,
        sleep=lambda _: None,
    )

    assert summary.results[0].status == "succeeded"
    table = catalog.tables[f"{INGEST_NAMESPACE}.brampton_permits_raw"]
    assert {"A", "B", "native_geom"} <= set(table.arrow_schema.names)
    rows = [row for appended in table.appended for row in appended.to_pylist()]
    assert len(rows) == 2
    assert rows[0].get("native_geom") is None
    assert str(rows[1]["native_geom"]).startswith("POINT ")
    assert rows[1]["B"] == "b2"


def test_arcgis_cross_run_schema_drift_preserves_columns(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    adapter = ArcgisGeoJsonAdapter(_city("brampton_building_permits"))
    pages = [
        _page([_feature(1, properties={"A": "a1", "B": "b1"}, geometry=_point())]),
        _page([_feature(2, properties={"A": "a2", "B": "b2", "C": "c2"}, geometry=_point())]),
        _page([_feature(3, properties={"A": "a3", "C": "c3"}, geometry=_point())]),
    ]
    catalog = FakeCatalog()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=pages.pop(0))

    def run_once() -> None:
        run_sources(
            [adapter],
            config=load_ingestion_config(),
            settings=settings,
            mode="live",
            pipelines_dir=tmp_path / "pipelines",
            environ={"APP_USER_AGENT": "canadian-buildings-test/0.0.0"},
            destination_factory=_destination_factory(catalog),
            landing_factory=_forbid_landing,
            transport=httpx.MockTransport(handler),
            now=lambda: FIXED_TIME,
            batch_id_factory=lambda source_id: BATCH,
            sleep=lambda _: None,
        )

    run_once()
    run_once()
    run_once()

    table = catalog.tables[f"{INGEST_NAMESPACE}.brampton_permits_raw"]
    assert set(table.arrow_schema.names) >= {"OBJECTID", "A", "B", "C"}
    assert len(table.appended) == 3
    assert len(table.schema_updates) == 1
    assert table.appended[0].column("B").to_pylist() == ["b1"]
    assert table.appended[1].column("C").to_pylist() == ["c2"]
    assert table.appended[2].column("B").to_pylist() == [None]
    assert table.appended[2].column("C").to_pylist() == ["c3"]
