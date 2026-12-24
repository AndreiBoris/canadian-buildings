"""Per-city isolation across the real municipal adapters."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx
from tests.ingest.fakes import FakeCatalog, FakeS3

from canadian_buildings.config import load_cities, load_ingestion_config
from canadian_buildings.config.models import ArcgisCity, CkanCity, CkanPackage
from canadian_buildings.ingest.iceberg_destination import (
    INGEST_NAMESPACE,
    build_raw_iceberg_destination,
)
from canadian_buildings.ingest.landing import LandingCache
from canadian_buildings.ingest.municipal.arcgis import ArcgisGeoJsonAdapter
from canadian_buildings.ingest.municipal.ckan import CkanStaticCsvAdapter
from canadian_buildings.ingest.runner import run_sources
from canadian_buildings.lakehouse.settings import LakehouseSettings

FIXED_TIME = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
BATCH = "batch-fixed"
ACTIVE_URL = "https://example.invalid/active.csv"
CLEARED_URL = "https://example.invalid/cleared.csv"


def _ckan_city() -> CkanCity:
    return next(
        city
        for city in load_cities()
        if isinstance(city, CkanCity) and city.source_id == "toronto_building_permits"
    )


def _arcgis_city(source_id: str) -> ArcgisCity:
    return next(
        city
        for city in load_cities()
        if isinstance(city, ArcgisCity) and city.source_id == source_id
    )


def _ckan_package(city: CkanCity, feed_name: str) -> CkanPackage:
    return next(package for package in city.endpoint.packages if package.feed_name == feed_name)


def _ckan_resource(package: CkanPackage, url: str) -> dict[str, Any]:
    return {"id": package.resource_id, "format": "CSV", "url": url}


def _feature(oid: int) -> dict[str, Any]:
    return {
        "type": "Feature",
        "properties": {"OBJECTID": oid, "ADDRESS": "123 FAKE ST"},
        "geometry": {"type": "Point", "coordinates": [-79.2, 43.5]},
    }


def _page() -> dict[str, Any]:
    return {
        "type": "FeatureCollection",
        "features": [_feature(1)],
        "exceededTransferLimit": None,
    }


def _destination_factory(catalog: FakeCatalog):
    return lambda settings, namespace: build_raw_iceberg_destination(
        settings,
        namespace,
        catalog_factory=cast(Any, lambda _: catalog),
    )


def _run(
    adapters: list[Any],
    settings: LakehouseSettings,
    catalog: FakeCatalog,
    tmp_path: Path,
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    landing: FakeS3 | None = None,
) -> Any:
    fake_s3 = landing if landing is not None else FakeS3()
    return run_sources(
        adapters,
        config=load_ingestion_config(),
        settings=settings,
        mode="live",
        pipelines_dir=tmp_path / "pipelines",
        environ={"APP_USER_AGENT": "canadian-buildings-test/0.0.0"},
        destination_factory=_destination_factory(catalog),
        landing_factory=lambda resolved, http: LandingCache(
            resolved, s3=fake_s3, http=http, tmp_dir=tmp_path / "landing"
        ),
        transport=httpx.MockTransport(handler),
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: BATCH,
        sleep=lambda _: None,
    )


def test_toronto_failure_is_isolated_from_arcgis_cities(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    adapters = [
        CkanStaticCsvAdapter(_ckan_city()),
        ArcgisGeoJsonAdapter(_arcgis_city("brampton_building_permits")),
        ArcgisGeoJsonAdapter(_arcgis_city("kitchener_building_permits")),
    ]
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/package_show"):
            return httpx.Response(400, text=f"rejected {secret} BUILDER_NAME=FAKE BUILDER")
        return httpx.Response(200, json=_page())

    catalog = FakeCatalog()
    summary = _run(adapters, settings, catalog, tmp_path, handler)

    assert [result.status for result in summary.results] == [
        "failed",
        "succeeded",
        "succeeded",
    ]
    assert summary.results[0].error is not None
    assert "400" in summary.results[0].error
    assert secret not in summary.to_json()
    assert "FAKE BUILDER" not in summary.to_json()
    assert set(catalog.tables) == {
        f"{INGEST_NAMESPACE}.brampton_permits_raw",
        f"{INGEST_NAMESPACE}.kitchener_permits_raw",
    }


def test_arcgis_failure_is_isolated_from_toronto_and_other_city(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    adapters = [
        CkanStaticCsvAdapter(_ckan_city()),
        ArcgisGeoJsonAdapter(_arcgis_city("brampton_building_permits")),
        ArcgisGeoJsonAdapter(_arcgis_city("kitchener_building_permits")),
    ]
    active_csv = b"_id,PERMIT_NUM\n1,A\n"
    cleared_csv = b"_id,PERMIT_NUM\n2,B\n"

    city = _ckan_city()
    active = _ckan_package(city, "active")
    cleared = _ckan_package(city, "cleared")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/package_show"):
            package_id = request.url.params["id"]
            if package_id == active.package_id:
                resource = _ckan_resource(active, ACTIVE_URL)
            else:
                resource = _ckan_resource(cleared, CLEARED_URL)
            return httpx.Response(
                200,
                json={"success": True, "result": {"resources": [resource]}},
            )
        if str(request.url) == ACTIVE_URL:
            return httpx.Response(200, content=active_csv)
        if str(request.url) == CLEARED_URL:
            return httpx.Response(200, content=cleared_csv)
        if "brampton" in request.url.host:
            return httpx.Response(200, json={"error": {"code": 503}})
        return httpx.Response(200, json=_page())

    catalog = FakeCatalog()
    summary = _run(adapters, settings, catalog, tmp_path, handler)

    assert [result.status for result in summary.results] == [
        "succeeded",
        "failed",
        "succeeded",
    ]
    assert summary.results[1].error is not None
    assert "503" in summary.results[1].error
    assert set(catalog.tables) == {
        f"{INGEST_NAMESPACE}.toronto_permits_raw",
        f"{INGEST_NAMESPACE}.kitchener_permits_raw",
    }
    assert summary.results[0].landing
