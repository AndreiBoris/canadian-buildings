"""Toronto CKAN static-CSV adapter: landing cache, feed URLs, and CSV edges."""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from tests.ingest.fakes import FakeCatalog, FakeS3

from canadian_buildings.config import load_cities, load_http_defaults, load_ingestion_config
from canadian_buildings.config.models import CkanCity, CkanPackage
from canadian_buildings.ingest.adapters import AdapterBatch, AdapterContext
from canadian_buildings.ingest.errors import IngestConfigError, IngestError
from canadian_buildings.ingest.http import HttpClient, http_policy
from canadian_buildings.ingest.iceberg_destination import (
    INGEST_NAMESPACE,
    build_raw_iceberg_destination,
)
from canadian_buildings.ingest.landing import LandingCache
from canadian_buildings.ingest.municipal.ckan import CkanStaticCsvAdapter
from canadian_buildings.ingest.runner import run_sources
from canadian_buildings.lakehouse.settings import LakehouseSettings

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_ROOT = REPO_ROOT / "tests" / "fixtures"
FIXED_TIME = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
BATCH = "batch-fixed"
ACTIVE_URL = "https://example.invalid/active.csv"
CLEARED_URL = "https://example.invalid/cleared.csv"
ARCHIVE_URL = "https://example.invalid/archive.csv"
DECOY_URL = "https://example.invalid/decoy.csv"
UNRELATED_RESOURCE_ID = "unrelated-resource-id"


def _toronto_city() -> CkanCity:
    return next(
        city
        for city in load_cities()
        if isinstance(city, CkanCity) and city.source_id == "toronto_building_permits"
    )


def _package(city: CkanCity, feed_name: str) -> CkanPackage:
    return next(package for package in city.endpoint.packages if package.feed_name == feed_name)


def _resource(package: CkanPackage, url: str, **extra: Any) -> dict[str, Any]:
    return {"id": package.resource_id, "format": "CSV", "url": url, **extra}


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


def _csv_bytes(header: list[str], rows: list[list[str]]) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(header)
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


def _package_payload(resources: list[dict[str, Any]]) -> dict[str, Any]:
    return {"success": True, "result": {"resources": resources}}


def _package_response(resources: list[dict[str, Any]]) -> httpx.Response:
    return httpx.Response(200, json=_package_payload(resources))


def _context(
    adapter: CkanStaticCsvAdapter,
    *,
    offline: bool,
    http: HttpClient | None,
    landing: LandingCache | None,
) -> AdapterContext:
    return AdapterContext(
        spec=adapter.spec(),
        offline=offline,
        data_origin="synthetic" if offline else "real",
        batch_id=BATCH,
        ingested_at=FIXED_TIME,
        http=http,
        landing=landing,
        fixtures_root=FIXTURES_ROOT,
    )


def _consume(batches: Iterable[AdapterBatch]) -> list[tuple[str, dict[str, Any]]]:
    rows: list[tuple[str, dict[str, Any]]] = []
    for batch in batches:
        for row in batch.rows:
            rows.append((batch.source_url, dict(row)))
    return rows


def _assert_no_downloads(requested: list[str], fake: FakeS3) -> None:
    assert all(httpx.URL(url).path.endswith("/package_show") for url in requested)
    assert fake.operations("put_object") == []


def _destination_factory(catalog: FakeCatalog):
    return lambda settings, namespace: build_raw_iceberg_destination(
        settings,
        namespace,
        catalog_factory=cast(Any, lambda _: catalog),
    )


def test_toronto_live_fetches_both_feeds_through_landing(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    city = _toronto_city()
    active = _package(city, "active")
    cleared = _package(city, "cleared")
    adapter = CkanStaticCsvAdapter(city)
    fake = FakeS3()
    active_csv = _csv_bytes(
        ["_id", "PERMIT_NUM", "STATUS"],
        [["1", "A", "Issued"], ["2", "B", "Closed"]],
    )
    cleared_csv = _csv_bytes(["_id", "PERMIT_NUM", "STATUS"], [["3", "C", "Closed"]])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/package_show"):
            package_id = request.url.params["id"]
            if package_id == active.package_id:
                return _package_response(
                    [_resource(active, ACTIVE_URL, last_modified="2026-12-04T00:00:00")]
                )
            if package_id == cleared.package_id:
                return _package_response(
                    [_resource(cleared, CLEARED_URL, last_modified="2026-12-04T00:00:00")]
                )
            raise AssertionError(f"unexpected package: {package_id}")
        if str(request.url) == ACTIVE_URL:
            return httpx.Response(
                200,
                content=active_csv,
                headers={"ETag": '"active-v1"', "Last-Modified": "Wed, 01 Jan 2026 00:00:00 GMT"},
            )
        if str(request.url) == CLEARED_URL:
            return httpx.Response(
                200,
                content=cleared_csv,
                headers={"ETag": '"cleared-v1"', "Last-Modified": "Wed, 01 Jan 2026 00:00:00 GMT"},
            )
        raise AssertionError(f"unexpected URL: {request.url}")

    sleeps: list[float] = []
    client = _client(handler, sleep=sleeps.append)
    cache = LandingCache(settings, s3=fake, http=client, tmp_dir=tmp_path / "landing")
    try:
        batches = list(
            adapter.batches(_context(adapter, offline=False, http=client, landing=cache))
        )

        assert [batch.source_url for batch in batches] == [ACTIVE_URL, CLEARED_URL]
        assert sleeps.count(city.pagination.interval_ms / 1000.0) == 1
        assert [fetch.cache_status for fetch in cache.fetches()] == ["refreshed", "refreshed"]
        rows = _consume(batches)
        assert [url for url, _ in rows] == [ACTIVE_URL, ACTIVE_URL, CLEARED_URL]
        assert [row["PERMIT_NUM"] for _, row in rows] == ["A", "B", "C"]

        landing_keys = [key for _, key in fake.objects]
        assert len(landing_keys) == 4
        assert all(key.startswith("toronto_building_permits/") for key in landing_keys)
        assert list((tmp_path / "landing").iterdir()) == []
    finally:
        cache.close()
        client.close()


def test_toronto_second_run_reuses_landing_cache_hits(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    city = _toronto_city()
    active = _package(city, "active")
    cleared = _package(city, "cleared")
    adapter = CkanStaticCsvAdapter(city)
    fake = FakeS3()
    active_csv = _csv_bytes(["_id", "PERMIT_NUM"], [["1", "A"], ["2", "B"]])
    cleared_csv = _csv_bytes(["_id", "PERMIT_NUM"], [["3", "C"]])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/package_show"):
            package_id = request.url.params["id"]
            if package_id == active.package_id:
                return _package_response(
                    [_resource(active, ACTIVE_URL, last_modified="2026-12-04T00:00:00")]
                )
            if package_id == cleared.package_id:
                return _package_response(
                    [_resource(cleared, CLEARED_URL, last_modified="2026-12-04T00:00:00")]
                )
            raise AssertionError(f"unexpected package: {package_id}")
        if str(request.url) in {ACTIVE_URL, CLEARED_URL}:
            if request.headers.get("If-None-Match"):
                return httpx.Response(304)
            content = active_csv if str(request.url) == ACTIVE_URL else cleared_csv
            return httpx.Response(
                200,
                content=content,
                headers={"ETag": '"v1"', "Last-Modified": "Wed, 01 Jan 2026 00:00:00 GMT"},
            )
        raise AssertionError(f"unexpected URL: {request.url}")

    client = _client(handler)
    first = LandingCache(settings, s3=fake, http=client, tmp_dir=tmp_path / "landing")
    try:
        _consume(
            list(adapter.batches(_context(adapter, offline=False, http=client, landing=first)))
        )
        uploads = len(fake.operations("put_object"))
    finally:
        first.close()

    second = LandingCache(settings, s3=fake, http=client, tmp_dir=tmp_path / "landing")
    try:
        rows = _consume(
            list(adapter.batches(_context(adapter, offline=False, http=client, landing=second)))
        )
        assert [fetch.cache_status for fetch in second.fetches()] == ["hit", "hit"]
        assert len(fake.operations("put_object")) == uploads
        assert [row["PERMIT_NUM"] for _, row in rows] == ["A", "B", "C"]
    finally:
        second.close()
        client.close()


def test_toronto_rows_carry_per_feed_source_url_under_shared_source_id(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    city = _toronto_city()
    active = _package(city, "active")
    cleared = _package(city, "cleared")
    adapter = CkanStaticCsvAdapter(city)
    fake = FakeS3()
    active_csv = _csv_bytes(["_id", "PERMIT_NUM"], [["1", "A"], ["2", "B"]])
    cleared_csv = _csv_bytes(["_id", "PERMIT_NUM"], [["3", "C"]])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/package_show"):
            package_id = request.url.params["id"]
            if package_id == active.package_id:
                return _package_response([_resource(active, ACTIVE_URL)])
            if package_id == cleared.package_id:
                return _package_response([_resource(cleared, CLEARED_URL)])
            raise AssertionError(f"unexpected package: {package_id}")
        if str(request.url) == ACTIVE_URL:
            return httpx.Response(200, content=active_csv)
        if str(request.url) == CLEARED_URL:
            return httpx.Response(200, content=cleared_csv)
        raise AssertionError(f"unexpected URL: {request.url}")

    catalog = FakeCatalog()
    summary = run_sources(
        [adapter],
        config=load_ingestion_config(),
        settings=settings,
        mode="live",
        pipelines_dir=tmp_path / "pipelines",
        environ={"APP_USER_AGENT": "canadian-buildings-test/0.0.0"},
        destination_factory=_destination_factory(catalog),
        landing_factory=lambda resolved, http: LandingCache(
            resolved, s3=fake, http=http, tmp_dir=tmp_path / "landing"
        ),
        transport=httpx.MockTransport(handler),
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: BATCH,
        sleep=lambda _: None,
    )

    assert summary.results[0].status == "succeeded"
    assert summary.results[0].table == "toronto_permits_raw"
    assert summary.results[0].rows == 3
    assert [entry["cache_status"] for entry in summary.results[0].landing] == [
        "refreshed",
        "refreshed",
    ]

    table = catalog.tables[f"{INGEST_NAMESPACE}.toronto_permits_raw"]
    source_urls = [
        value for appended in table.appended for value in appended.column("_source_url").to_pylist()
    ]
    source_ids = [
        value for appended in table.appended for value in appended.column("_source_id").to_pylist()
    ]
    origins = [
        value
        for appended in table.appended
        for value in appended.column("_data_origin").to_pylist()
    ]
    cities = [
        value for appended in table.appended for value in appended.column("_city").to_pylist()
    ]
    assert source_urls == [ACTIVE_URL, ACTIVE_URL, CLEARED_URL]
    assert source_ids == ["toronto_building_permits"] * 3
    assert origins == ["real"] * 3
    assert cities == ["toronto"] * 3


def test_toronto_config_pins_documented_resource_ids_and_archive_is_disabled() -> None:
    city = _toronto_city()
    packages = {package.feed_name: package for package in city.endpoint.packages}

    assert set(packages) == {"active", "cleared", "historical"}
    assert city.enabled is True
    assert packages["active"].enabled is True
    assert packages["active"].package_id == "building-permits-active-permits"
    assert packages["active"].resource_id == "dfce3b7b-4f17-4a9d-9155-5e390a5ffa97"
    assert packages["cleared"].enabled is True
    assert packages["cleared"].package_id == "building-permits-cleared-permits"
    assert packages["cleared"].resource_id == "b41c3e9e-4d2d-4b09-a789-9569d8da407c"
    assert packages["historical"].enabled is False
    assert packages["historical"].package_id == "building-permits-cleared-permits"
    assert packages["historical"].resource_id == "c647bdae-0127-425e-86e6-2d88ff0e2adf"


def test_toronto_explicit_resource_id_wins_over_newer_unrelated_csv(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    city = _toronto_city()
    active = _package(city, "active")
    cleared = _package(city, "cleared")
    adapter = CkanStaticCsvAdapter(city)
    fake = FakeS3()
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path.endswith("/package_show"):
            package_id = request.url.params["id"]
            if package_id == active.package_id:
                return _package_response([_resource(active, ACTIVE_URL)])
            return _package_response(
                [
                    _resource(cleared, CLEARED_URL, last_modified="2025-01-01"),
                    {
                        "id": UNRELATED_RESOURCE_ID,
                        "format": "CSV",
                        "url": DECOY_URL,
                        "last_modified": "2026-12-04T00:00:00",
                    },
                ]
            )
        if str(request.url) == ACTIVE_URL:
            return httpx.Response(200, content=_csv_bytes(["_id"], [["1"]]))
        if str(request.url) == CLEARED_URL:
            return httpx.Response(200, content=_csv_bytes(["_id"], [["3"]]))
        raise AssertionError(f"unexpected URL: {request.url}")

    client = _client(handler)
    cache = LandingCache(settings, s3=fake, http=client, tmp_dir=tmp_path / "landing")
    try:
        batches = list(
            adapter.batches(_context(adapter, offline=False, http=client, landing=cache))
        )
        rows = _consume(batches)
    finally:
        cache.close()
        client.close()

    assert [batch.source_url for batch in batches] == [ACTIVE_URL, CLEARED_URL]
    assert len(rows) == 2
    assert CLEARED_URL in requested
    assert DECOY_URL not in requested


def test_toronto_selection_ignores_resource_name_and_description(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    city = _toronto_city()
    active = _package(city, "active")
    cleared = _package(city, "cleared")
    adapter = CkanStaticCsvAdapter(city)
    fake = FakeS3()
    requested: list[str] = []
    historical_cleared_url = "https://example.invalid/historical-2000-2016.csv"

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path.endswith("/package_show"):
            package_id = request.url.params["id"]
            if package_id == active.package_id:
                return _package_response([_resource(active, ACTIVE_URL)])
            return _package_response(
                [
                    _resource(
                        cleared,
                        historical_cleared_url,
                        name="historical 2000-2016 archive",
                        description="historical 2000-2016 archive",
                    ),
                    {
                        "id": UNRELATED_RESOURCE_ID,
                        "format": "CSV",
                        "url": DECOY_URL,
                        "last_modified": "2026-12-04T00:00:00",
                    },
                ]
            )
        if str(request.url) == ACTIVE_URL:
            return httpx.Response(200, content=_csv_bytes(["_id"], [["1"]]))
        if str(request.url) == historical_cleared_url:
            return httpx.Response(200, content=_csv_bytes(["_id"], [["3"]]))
        raise AssertionError(f"unexpected URL: {request.url}")

    client = _client(handler)
    cache = LandingCache(settings, s3=fake, http=client, tmp_dir=tmp_path / "landing")
    try:
        rows = _consume(
            list(adapter.batches(_context(adapter, offline=False, http=client, landing=cache)))
        )
    finally:
        cache.close()
        client.close()

    assert len(rows) == 2
    assert historical_cleared_url in requested
    assert DECOY_URL not in requested


def test_toronto_archive_disabled_by_default_is_not_fetched(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    city = _toronto_city()
    active = _package(city, "active")
    cleared = _package(city, "cleared")
    historical = _package(city, "historical")
    adapter = CkanStaticCsvAdapter(city)
    fake = FakeS3()
    requested: list[str] = []
    package_show_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path.endswith("/package_show"):
            package_id = request.url.params["id"]
            package_show_calls.append(package_id)
            if package_id == active.package_id:
                return _package_response([_resource(active, ACTIVE_URL)])
            return _package_response(
                [
                    _resource(cleared, CLEARED_URL, last_modified="2025-01-01"),
                    _resource(
                        historical,
                        ARCHIVE_URL,
                        name="resource-b",
                        last_modified="2026-12-04T00:00:00",
                    ),
                ]
            )
        if str(request.url) == ACTIVE_URL:
            return httpx.Response(200, content=_csv_bytes(["_id"], [["1"]]))
        if str(request.url) == CLEARED_URL:
            return httpx.Response(200, content=_csv_bytes(["_id"], [["3"]]))
        raise AssertionError(f"unexpected URL: {request.url}")

    client = _client(handler)
    cache = LandingCache(settings, s3=fake, http=client, tmp_dir=tmp_path / "landing")
    try:
        batches = list(
            adapter.batches(_context(adapter, offline=False, http=client, landing=cache))
        )
        rows = _consume(batches)
    finally:
        cache.close()
        client.close()

    assert [batch.source_url for batch in batches] == [ACTIVE_URL, CLEARED_URL]
    assert len(rows) == 2
    assert package_show_calls == [active.package_id, cleared.package_id]
    assert ARCHIVE_URL not in requested


def test_toronto_archive_enabled_loads_with_archive_source_url(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    base = _toronto_city()
    city = base.model_copy(
        update={
            "endpoint": base.endpoint.model_copy(
                update={
                    "packages": [
                        package.model_copy(update={"enabled": True})
                        for package in base.endpoint.packages
                    ]
                }
            )
        }
    )
    active = _package(city, "active")
    cleared = _package(city, "cleared")
    historical = _package(city, "historical")
    adapter = CkanStaticCsvAdapter(city)
    fake = FakeS3()
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path.endswith("/package_show"):
            package_id = request.url.params["id"]
            if package_id == active.package_id:
                return _package_response([_resource(active, ACTIVE_URL)])
            return _package_response(
                [
                    _resource(cleared, CLEARED_URL),
                    _resource(historical, ARCHIVE_URL),
                ]
            )
        if str(request.url) == ACTIVE_URL:
            return httpx.Response(
                200,
                content=_csv_bytes(["_id", "PERMIT_NUM"], [["1", "A"], ["2", "B"]]),
            )
        if str(request.url) == CLEARED_URL:
            return httpx.Response(200, content=_csv_bytes(["_id", "PERMIT_NUM"], [["3", "C"]]))
        if str(request.url) == ARCHIVE_URL:
            return httpx.Response(200, content=_csv_bytes(["_id", "PERMIT_NUM"], [["4", "D"]]))
        raise AssertionError(f"unexpected URL: {request.url}")

    catalog = FakeCatalog()
    summary = run_sources(
        [adapter],
        config=load_ingestion_config(),
        settings=settings,
        mode="live",
        pipelines_dir=tmp_path / "pipelines",
        environ={"APP_USER_AGENT": "canadian-buildings-test/0.0.0"},
        destination_factory=_destination_factory(catalog),
        landing_factory=lambda resolved, http: LandingCache(
            resolved, s3=fake, http=http, tmp_dir=tmp_path / "landing"
        ),
        transport=httpx.MockTransport(handler),
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: BATCH,
        sleep=lambda _: None,
    )

    assert summary.results[0].status == "succeeded"
    assert summary.results[0].rows == 4
    assert [entry["cache_status"] for entry in summary.results[0].landing] == [
        "refreshed",
        "refreshed",
        "refreshed",
    ]
    assert ARCHIVE_URL in requested

    table = catalog.tables[f"{INGEST_NAMESPACE}.toronto_permits_raw"]
    source_urls = [
        value for appended in table.appended for value in appended.column("_source_url").to_pylist()
    ]
    source_ids = [
        value for appended in table.appended for value in appended.column("_source_id").to_pylist()
    ]
    assert source_urls == [ACTIVE_URL, ACTIVE_URL, CLEARED_URL, ARCHIVE_URL]
    assert source_ids == ["toronto_building_permits"] * 4


def test_toronto_missing_configured_resource_fails_closed(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    city = _toronto_city()
    active = _package(city, "active")
    cleared = _package(city, "cleared")
    adapter = CkanStaticCsvAdapter(city)
    fake = FakeS3()
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path.endswith("/package_show"):
            package_id = request.url.params["id"]
            if package_id == active.package_id:
                return _package_response([_resource(active, ACTIVE_URL)])
            return _package_response(
                [
                    {
                        "id": UNRELATED_RESOURCE_ID,
                        "format": "CSV",
                        "url": DECOY_URL,
                    }
                ]
            )
        raise AssertionError(f"unexpected URL: {request.url}")

    client = _client(handler)
    cache = LandingCache(settings, s3=fake, http=client, tmp_dir=tmp_path / "landing")
    try:
        with pytest.raises(IngestConfigError, match=cleared.resource_id) as exc_info:
            list(adapter.batches(_context(adapter, offline=False, http=client, landing=cache)))
    finally:
        cache.close()
        client.close()

    assert "no resource" in str(exc_info.value)
    _assert_no_downloads(requested, fake)


def test_toronto_duplicate_resource_id_fails_closed(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    city = _toronto_city()
    active = _package(city, "active")
    cleared = _package(city, "cleared")
    adapter = CkanStaticCsvAdapter(city)
    fake = FakeS3()
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path.endswith("/package_show"):
            package_id = request.url.params["id"]
            if package_id == active.package_id:
                return _package_response([_resource(active, ACTIVE_URL)])
            return _package_response(
                [
                    _resource(cleared, CLEARED_URL),
                    _resource(cleared, DECOY_URL),
                ]
            )
        raise AssertionError(f"unexpected URL: {request.url}")

    client = _client(handler)
    cache = LandingCache(settings, s3=fake, http=client, tmp_dir=tmp_path / "landing")
    try:
        with pytest.raises(IngestConfigError, match="2 resources") as exc_info:
            list(adapter.batches(_context(adapter, offline=False, http=client, landing=cache)))
    finally:
        cache.close()
        client.close()

    assert cleared.resource_id in str(exc_info.value)
    _assert_no_downloads(requested, fake)


def test_toronto_duplicate_resolved_url_fails_closed(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    base = _toronto_city()
    city = base.model_copy(
        update={
            "endpoint": base.endpoint.model_copy(
                update={
                    "packages": [
                        package.model_copy(update={"enabled": True})
                        for package in base.endpoint.packages
                    ]
                }
            )
        }
    )
    active = _package(city, "active")
    cleared = _package(city, "cleared")
    historical = _package(city, "historical")
    adapter = CkanStaticCsvAdapter(city)
    fake = FakeS3()
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path.endswith("/package_show"):
            package_id = request.url.params["id"]
            if package_id == active.package_id:
                return _package_response([_resource(active, ACTIVE_URL)])
            return _package_response(
                [
                    _resource(cleared, CLEARED_URL),
                    _resource(historical, CLEARED_URL),
                ]
            )
        raise AssertionError(f"unexpected URL: {request.url}")

    client = _client(handler)
    cache = LandingCache(settings, s3=fake, http=client, tmp_dir=tmp_path / "landing")
    try:
        with pytest.raises(IngestConfigError, match="same URL") as exc_info:
            list(adapter.batches(_context(adapter, offline=False, http=client, landing=cache)))
    finally:
        cache.close()
        client.close()

    message = str(exc_info.value)
    assert "'cleared'" in message
    assert "'historical'" in message
    assert CLEARED_URL in message
    _assert_no_downloads(requested, fake)


def test_toronto_selected_resource_not_csv_fails_closed(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    city = _toronto_city()
    active = _package(city, "active")
    cleared = _package(city, "cleared")
    adapter = CkanStaticCsvAdapter(city)
    fake = FakeS3()
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path.endswith("/package_show"):
            package_id = request.url.params["id"]
            if package_id == active.package_id:
                return _package_response([_resource(active, ACTIVE_URL)])
            return _package_response(
                [
                    _resource(cleared, CLEARED_URL, format="JSON"),
                    {
                        "id": UNRELATED_RESOURCE_ID,
                        "format": "CSV",
                        "url": DECOY_URL,
                    },
                ]
            )
        raise AssertionError(f"unexpected URL: {request.url}")

    client = _client(handler)
    cache = LandingCache(settings, s3=fake, http=client, tmp_dir=tmp_path / "landing")
    try:
        with pytest.raises(IngestConfigError, match="not CSV") as exc_info:
            list(adapter.batches(_context(adapter, offline=False, http=client, landing=cache)))
    finally:
        cache.close()
        client.close()

    assert cleared.resource_id in str(exc_info.value)
    _assert_no_downloads(requested, fake)


def test_toronto_selected_resource_missing_url_fails_closed(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    city = _toronto_city()
    active = _package(city, "active")
    cleared = _package(city, "cleared")
    adapter = CkanStaticCsvAdapter(city)
    fake = FakeS3()
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path.endswith("/package_show"):
            package_id = request.url.params["id"]
            if package_id == active.package_id:
                return _package_response([_resource(active, ACTIVE_URL)])
            return _package_response(
                [
                    {"id": cleared.resource_id, "format": "CSV"},
                    {
                        "id": UNRELATED_RESOURCE_ID,
                        "format": "CSV",
                        "url": DECOY_URL,
                    },
                ]
            )
        raise AssertionError(f"unexpected URL: {request.url}")

    client = _client(handler)
    cache = LandingCache(settings, s3=fake, http=client, tmp_dir=tmp_path / "landing")
    try:
        with pytest.raises(IngestConfigError, match="no URL") as exc_info:
            list(adapter.batches(_context(adapter, offline=False, http=client, landing=cache)))
    finally:
        cache.close()
        client.close()

    assert cleared.resource_id in str(exc_info.value)
    _assert_no_downloads(requested, fake)


def test_toronto_all_packages_disabled_fails_closed(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    base = _toronto_city()
    city = base.model_copy(
        update={
            "endpoint": base.endpoint.model_copy(
                update={
                    "packages": [
                        package.model_copy(update={"enabled": False})
                        for package in base.endpoint.packages
                    ]
                }
            )
        }
    )
    adapter = CkanStaticCsvAdapter(city)
    fake = FakeS3()
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        raise AssertionError("all-disabled city must not issue HTTP requests")

    client = _client(handler)
    cache = LandingCache(settings, s3=fake, http=client, tmp_dir=tmp_path / "landing")
    try:
        with pytest.raises(IngestConfigError, match="no enabled packages"):
            list(adapter.batches(_context(adapter, offline=False, http=client, landing=cache)))
        with pytest.raises(IngestConfigError, match="no enabled packages"):
            list(adapter.batches(_context(adapter, offline=True, http=None, landing=None)))
    finally:
        cache.close()
        client.close()

    assert requested == []
    assert fake.operations("put_object") == []


def test_toronto_invalid_utf8_csv_fails_closed(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    city = _toronto_city()
    active = _package(city, "active")
    cleared = _package(city, "cleared")
    adapter = CkanStaticCsvAdapter(city)
    invalid = b"_id,PERMIT_NUM\n1,\xff\n"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/package_show"):
            package_id = request.url.params["id"]
            if package_id == active.package_id:
                return _package_response([_resource(active, ACTIVE_URL)])
            return _package_response([_resource(cleared, CLEARED_URL)])
        if str(request.url) in {ACTIVE_URL, CLEARED_URL}:
            return httpx.Response(200, content=invalid)
        raise AssertionError(f"unexpected URL: {request.url}")

    client = _client(handler)
    cache = LandingCache(settings, s3=FakeS3(), http=client, tmp_dir=tmp_path / "landing")
    try:
        with pytest.raises(IngestError, match="UnicodeDecodeError") as exc_info:
            _consume(
                list(adapter.batches(_context(adapter, offline=False, http=client, landing=cache)))
            )
    finally:
        cache.close()
        client.close()

    message = str(exc_info.value)
    assert "toronto_building_permits" in message
    assert "\xff" not in message
    assert "PERMIT_NUM" not in message


def test_toronto_divergent_feed_schemas_preserve_columns(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    city = _toronto_city()
    active = _package(city, "active")
    cleared = _package(city, "cleared")
    adapter = CkanStaticCsvAdapter(city)
    fake = FakeS3()
    active_csv = _csv_bytes(["_id", "PERMIT_NUM"], [["1", "A"], ["2", "B"]])
    cleared_csv = _csv_bytes(
        ["_id", "PERMIT_NUM", "COMPLETED_DATE"],
        [["3", "C", "2026-01-01"]],
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/package_show"):
            package_id = request.url.params["id"]
            if package_id == active.package_id:
                return _package_response([_resource(active, ACTIVE_URL)])
            return _package_response([_resource(cleared, CLEARED_URL)])
        if str(request.url) == ACTIVE_URL:
            return httpx.Response(200, content=active_csv)
        if str(request.url) == CLEARED_URL:
            return httpx.Response(200, content=cleared_csv)
        raise AssertionError(f"unexpected URL: {request.url}")

    catalog = FakeCatalog()
    summary = run_sources(
        [adapter],
        config=load_ingestion_config(),
        settings=settings,
        mode="live",
        pipelines_dir=tmp_path / "pipelines",
        environ={"APP_USER_AGENT": "canadian-buildings-test/0.0.0"},
        destination_factory=_destination_factory(catalog),
        landing_factory=lambda resolved, http: LandingCache(
            resolved, s3=fake, http=http, tmp_dir=tmp_path / "landing"
        ),
        transport=httpx.MockTransport(handler),
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: BATCH,
        sleep=lambda _: None,
    )

    assert summary.results[0].status == "succeeded"
    table = catalog.tables[f"{INGEST_NAMESPACE}.toronto_permits_raw"]
    assert {"_id", "PERMIT_NUM", "COMPLETED_DATE"} <= set(table.arrow_schema.names)
    rows = [row for appended in table.appended for row in appended.to_pylist()]
    assert [row["PERMIT_NUM"] for row in rows] == ["A", "B", "C"]
    assert [row.get("COMPLETED_DATE") for row in rows] == [None, None, "2026-01-01"]


def test_toronto_offline_uses_fixture_without_http_or_landing() -> None:
    city = _toronto_city()
    adapter = CkanStaticCsvAdapter(city)

    batches = list(adapter.batches(_context(adapter, offline=True, http=None, landing=None)))
    rows = _consume(batches)

    assert len(batches) == 1
    assert batches[0].source_url == city.endpoint.base_url
    assert len(rows) == 3
    assert rows[0][1]["_id"] == "1"
    assert "BUILDER_NAME" in rows[0][1]
    assert "_source_id" not in rows[0][1]


def test_toronto_extra_csv_columns_fail_closed(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    city = _toronto_city()
    active = _package(city, "active")
    cleared = _package(city, "cleared")
    adapter = CkanStaticCsvAdapter(city)
    csv_bytes = _csv_bytes(["_id", "PERMIT_NUM"], [["1", "A", "EXTRA"]])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/package_show"):
            package_id = request.url.params["id"]
            if package_id == active.package_id:
                return _package_response([_resource(active, ACTIVE_URL)])
            return _package_response([_resource(cleared, CLEARED_URL)])
        if str(request.url) in {ACTIVE_URL, CLEARED_URL}:
            return httpx.Response(200, content=csv_bytes)
        raise AssertionError(f"unexpected URL: {request.url}")

    client = _client(handler)
    cache = LandingCache(settings, s3=FakeS3(), http=client, tmp_dir=tmp_path / "landing")
    try:
        with pytest.raises(IngestError, match="extra columns") as exc_info:
            _consume(
                list(adapter.batches(_context(adapter, offline=False, http=client, landing=cache)))
            )
    finally:
        cache.close()
        client.close()

    message = str(exc_info.value)
    assert "toronto_building_permits" in message
    assert "EXTRA" not in message
