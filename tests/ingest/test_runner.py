"""Per-source fault isolation, provenance mapping, and landing attribution."""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from tests.ingest.fakes import FakeCatalog, StubAdapter, failing_adapter, rows_adapter

from canadian_buildings.config import load_ingestion_config
from canadian_buildings.ingest.adapters import AdapterBatch, AdapterContext, SourceSpec
from canadian_buildings.ingest.errors import IngestError
from canadian_buildings.ingest.iceberg_destination import (
    INGEST_NAMESPACE,
    build_raw_iceberg_destination,
)
from canadian_buildings.ingest.landing import LandingObject
from canadian_buildings.ingest.modes import DataMode
from canadian_buildings.ingest.runner import run_sources
from canadian_buildings.lakehouse.settings import LakehouseSettings

FIXED_TIME = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
BATCH = "batch-fixed"


def _destination_factory(catalog: FakeCatalog):
    return lambda settings, namespace: build_raw_iceberg_destination(
        settings,
        namespace,
        catalog_factory=cast(Any, lambda _: catalog),
    )


def _run(
    adapters: list[StubAdapter],
    settings: LakehouseSettings,
    catalog: FakeCatalog,
    tmp_path: Path,
    *,
    mode: DataMode = "fixtures",
    environ: dict[str, str] | None = None,
    landing_factory: Any = None,
) -> Any:
    kwargs: dict[str, Any] = {}
    if landing_factory is not None:
        kwargs["landing_factory"] = landing_factory
    return run_sources(
        adapters,
        config=load_ingestion_config(),
        settings=settings,
        mode=mode,
        pipelines_dir=tmp_path / "pipelines",
        environ=environ if environ is not None else {"APP_USER_AGENT": "test-agent"},
        destination_factory=_destination_factory(catalog),
        transport=httpx.MockTransport(lambda request: httpx.Response(200)),
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: BATCH,
        sleep=lambda _: None,
        **kwargs,
    )


def test_failing_source_does_not_abort_healthy_sources(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()
    catalog = FakeCatalog()
    adapters = [
        rows_adapter("healthy_one", [{"PERMIT_NUM": "1"}], table_name="healthy_one_raw"),
        failing_adapter("broken", RuntimeError(f"portal rejected {secret}")),
        rows_adapter("healthy_two", [{"PERMIT_NUM": "2"}], table_name="healthy_two_raw"),
    ]

    summary = _run(adapters, settings, catalog, tmp_path)

    assert [result.status for result in summary.results] == [
        "succeeded",
        "failed",
        "succeeded",
    ]
    assert summary.failed is True
    assert set(catalog.tables) == {
        f"{INGEST_NAMESPACE}.healthy_one_raw",
        f"{INGEST_NAMESPACE}.healthy_two_raw",
    }
    error = summary.results[1].error
    assert error is not None
    assert secret not in error
    assert "***" in error
    assert catalog.closed is True


def test_catalog_failure_marks_every_source_failed(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()

    def raising(settings: LakehouseSettings, namespace: str) -> Any:
        raise IngestError(f"catalog rejected {secret}")

    summary = run_sources(
        [
            rows_adapter("first", [{"a": "1"}]),
            rows_adapter("second", [{"a": "2"}]),
        ],
        config=load_ingestion_config(),
        settings=settings,
        mode="fixtures",
        pipelines_dir=tmp_path / "pipelines",
        destination_factory=raising,
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: BATCH,
    )

    assert [result.status for result in summary.results] == ["failed", "failed"]
    for result in summary.results:
        assert result.error is not None
        assert secret not in result.error
        assert "***" in result.error


def test_fixture_mode_marks_rows_synthetic_and_hides_http(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    catalog = FakeCatalog()
    adapter = rows_adapter("fixture_source", [{"a": "1"}])

    summary = _run([adapter], settings, catalog, tmp_path)

    context = adapter.seen[0]
    assert context.offline is True
    assert context.http is None
    assert context.landing is None
    assert context.data_origin == "synthetic"
    appended = catalog.tables[f"{INGEST_NAMESPACE}.permits_raw"].appended[0]
    assert appended.column("_data_origin").to_pylist() == ["synthetic"]
    assert summary.results[0].rows == 1
    assert summary.results[0].batch_id == BATCH


def test_live_mode_marks_rows_real(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    catalog = FakeCatalog()
    adapter = rows_adapter("live_source", [{"a": "1"}])

    _run([adapter], settings, catalog, tmp_path, mode="live")

    assert adapter.seen[0].data_origin == "real"
    assert adapter.seen[0].http is not None
    appended = catalog.tables[f"{INGEST_NAMESPACE}.permits_raw"].appended[0]
    assert appended.column("_data_origin").to_pylist() == ["real"]


def test_multi_feed_source_urls_are_per_batch(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    catalog = FakeCatalog()
    active = "https://example.invalid/active.csv"
    cleared = "https://example.invalid/cleared.csv"

    def batches(context: AdapterContext) -> Iterable[AdapterBatch]:
        return [
            AdapterBatch(source_url=active, rows=[{"PERMIT_NUM": "1"}, {"PERMIT_NUM": "2"}]),
            AdapterBatch(source_url=cleared, rows=[{"PERMIT_NUM": "3"}]),
        ]

    adapter = StubAdapter(
        source=rows_adapter("toronto_building_permits", []).source,
        batch_factory=batches,
    )

    _run([adapter], settings, catalog, tmp_path)

    appended = catalog.tables[f"{INGEST_NAMESPACE}.permits_raw"].appended[0]
    assert appended.column("_source_url").to_pylist() == [active, active, cleared]
    assert appended.column("_source_id").to_pylist() == ["toronto_building_permits"] * 3
    assert appended.column("_batch_id").to_pylist() == [BATCH] * 3
    assert appended.column("_ingested_at").to_pylist() == [FIXED_TIME] * 3


def test_landing_results_are_scoped_per_source(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    catalog = FakeCatalog()
    created: list[Any] = []

    class RecordingLanding:
        def __init__(self, resolved: LakehouseSettings, *, http: Any) -> None:
            self.entries: list[LandingObject] = []
            self.closed = False
            created.append(self)

        def fetches(self) -> tuple[LandingObject, ...]:
            return tuple(self.entries)

        def close(self) -> None:
            self.closed = True

    def batches_for(source_id: str):
        def batches(context: AdapterContext) -> Iterable[AdapterBatch]:
            assert context.landing is not None
            cast(Any, context.landing).entries.append(
                LandingObject(
                    source_id=source_id,
                    url=context.spec.source_url,
                    bucket="landing",
                    object_key=f"{source_id}/x/archive.zip",
                    manifest_key=f"{source_id}/x/manifest.json",
                    cache_status="hit",
                    upstream_etag=None,
                    upstream_last_modified=None,
                    size_bytes=10,
                )
            )
            return [AdapterBatch(source_url=context.spec.source_url, rows=[{"a": "1"}])]

        return batches

    adapters = [
        StubAdapter(rows_adapter("first", []).source, batches_for("first")),
        StubAdapter(rows_adapter("second", []).source, batches_for("second")),
    ]

    summary = _run(
        adapters,
        settings,
        catalog,
        tmp_path,
        mode="live",
        landing_factory=RecordingLanding,
    )

    assert [result.landing for result in summary.results] == [
        ({"url": "https://example.invalid/permits.csv", "cache_status": "hit", "size_bytes": 10},),
        ({"url": "https://example.invalid/permits.csv", "cache_status": "hit", "size_bytes": 10},),
    ]
    assert len(created) == 2
    assert all(cache.closed for cache in created)


def test_summary_json_is_stable_and_machine_readable(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    catalog = FakeCatalog()
    summary = _run(
        [rows_adapter("json_source", [{"a": "1"}])],
        settings,
        catalog,
        tmp_path,
    )

    payload = json.loads(summary.to_json())

    assert payload["schema_version"] == 1
    assert payload["mode"] == "fixtures"
    assert payload["namespace"] == INGEST_NAMESPACE
    assert payload["results"][0]["source_id"] == "json_source"
    assert payload["results"][0]["status"] == "succeeded"
    assert payload["results"][0]["table"] == "permits_raw"
    assert payload["results"][0]["rows"] == 1
    assert payload["results"][0]["landing"] == []


def test_source_without_landing_never_constructs_landing_cache(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    def raising(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("source declared uses_landing=False")

    source = SourceSpec(
        source_id="no_landing",
        source_url="https://example.invalid/no-landing",
        table_name="no_landing_raw",
        uses_landing=False,
    )
    adapter = StubAdapter(
        source=source,
        batch_factory=lambda context: [
            AdapterBatch(source_url=source.source_url, rows=[{"a": "1"}])
        ],
    )

    summary = _run(
        [adapter],
        settings,
        FakeCatalog(),
        tmp_path,
        mode="live",
        landing_factory=raising,
    )

    assert summary.results[0].status == "succeeded"
    assert adapter.seen[0].landing is None


def test_empty_batch_succeeds_without_creating_a_table(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    catalog = FakeCatalog()
    summary = _run([rows_adapter("empty_source", [])], settings, catalog, tmp_path)

    assert summary.results[0].status == "succeeded"
    assert summary.results[0].rows == 0
    assert catalog.tables == {}


@pytest.mark.parametrize("mode", ["fixtures", "live"])
def test_invalid_data_origin_is_never_produced(
    settings: LakehouseSettings,
    tmp_path: Path,
    mode: DataMode,
) -> None:
    catalog = FakeCatalog()
    adapter = rows_adapter("origin_source", [{"a": "1"}])

    _run([adapter], settings, catalog, tmp_path, mode=mode)

    appended = catalog.tables[f"{INGEST_NAMESPACE}.permits_raw"].appended[0]
    assert set(appended.column("_data_origin").to_pylist()) <= {"real", "synthetic"}
