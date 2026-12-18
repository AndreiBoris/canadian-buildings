"""Live Track A write-path spike: dlt -> Lakekeeper/Garage -> DuckDB.

The candidate under test is the thin ``@dlt.destination`` backed by
``get_iceberg_catalog()``. The OSS ``filesystem(table_format="iceberg")``
candidate was eliminated at lock time: ``dlt[filesystem]`` pulls ``s3fs`` ->
``aiobotocore``, which caps ``botocore<1.43.118`` against ``boto3>=1.44``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlparse

import pytest
from tests.infra.dlt_spike_support import (
    EVOLVED_COLUMNS,
    EVOLVED_ROWS,
    SPIKE_COLUMNS,
    SPIKE_NAMESPACE_PREFIX,
    SPIKE_ROWS,
    SPIKE_TABLE,
    build_iceberg_destination,
    duckdb_rows,
    list_keys,
    purge_spike_namespace,
    s3_prefix,
    write_rows,
)

from canadian_buildings.lakehouse.clients import get_s3_client
from canadian_buildings.lakehouse.settings import LakehouseSettings

pytestmark = [pytest.mark.infra, pytest.mark.infra_storage]

CANDIDATE: Final = "destination"
NAMESPACE: Final = f"{SPIKE_NAMESPACE_PREFIX}_{CANDIDATE}"
ORDER_COLUMN: Final = "PERMIT_NUM"
NESTED_COLUMN: Final = "nested"


def _expected_rows() -> list[dict[str, Any]]:
    expected: list[dict[str, Any]] = []
    for row in (*SPIKE_ROWS, *EVOLVED_ROWS):
        merged = {**row, "PERMIT_STATUS": row.get("PERMIT_STATUS")}
        expected.append({key: value for key, value in merged.items() if key != NESTED_COLUMN})
    return expected


def _comparable(row: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in row.items() if key != NESTED_COLUMN}


def _state_text(pipelines_dir: Path) -> str:
    chunks: list[str] = []
    for path in sorted(pipelines_dir.rglob("*")):
        if path.is_file():
            chunks.append(path.read_bytes().decode("utf-8", errors="ignore"))
    return "\n".join(chunks)


def _secrets(settings: LakehouseSettings) -> list[str]:
    return [
        settings.landing_rw.secret_access_key.get_secret_value(),
        settings.warehouse_rw.secret_access_key.get_secret_value(),
        settings.serving_rw.secret_access_key.get_secret_value(),
    ]


def _non_warehouse_credentials(settings: LakehouseSettings) -> list[str]:
    return [
        settings.landing_rw.access_key_id,
        settings.landing_rw.secret_access_key.get_secret_value(),
        settings.serving_rw.access_key_id,
        settings.serving_rw.secret_access_key.get_secret_value(),
    ]


def test_custom_destination_writes_verbatim_columns_and_evolves_schema(
    lakehouse_settings: LakehouseSettings,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RUNTIME__DLTHUB_TELEMETRY", "false")
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt-data"))
    monkeypatch.setenv("DLT_PROJECT_DIR", str(tmp_path / "dlt-project"))
    caplog.set_level(logging.DEBUG)
    settings = lakehouse_settings
    built = build_iceberg_destination(settings, NAMESPACE)
    s3 = get_s3_client("warehouse_rw", settings)
    bucket = settings.buckets.warehouse
    pipelines_dir = tmp_path / CANDIDATE
    location_prefix: str | None = None

    try:
        try:
            properties = built.catalog.properties
            assert properties["s3.endpoint"] == settings.s3_endpoint
            assert properties["s3.region"] == settings.s3_region
            assert properties["s3.path-style-access"] == "true"
            assert properties["s3.force-virtual-addressing"] == "false"
            assert properties["s3.resolve-region"] == "false"
            assert properties["s3.access-key-id"] == settings.warehouse_rw.access_key_id
            for credential in _non_warehouse_credentials(settings):
                assert credential not in properties.values()

            purge_spike_namespace(built.catalog, s3, bucket, NAMESPACE)
            assert not built.catalog.namespace_exists(NAMESPACE)

            write_rows(built, SPIKE_ROWS, pipelines_dir=pipelines_dir, pipeline_name=CANDIDATE)
            table = built.catalog.load_table(built.identifier)
            location_prefix = s3_prefix(table.location())
            assert urlparse(table.location()).netloc == bucket
            assert set(table.schema().column_names) == set(SPIKE_COLUMNS)
            assert not any(
                column.startswith(f"{SPIKE_TABLE}__") for column in table.schema().column_names
            )

            write_rows(built, EVOLVED_ROWS, pipelines_dir=pipelines_dir, pipeline_name=CANDIDATE)
            table.refresh()
            assert set(table.schema().column_names) == set(EVOLVED_COLUMNS)

            assert built.catalog.list_tables(NAMESPACE) == [(NAMESPACE, SPIKE_TABLE)]

            nested = sorted(
                json.loads(row[NESTED_COLUMN])["k"] for row in table.scan().to_arrow().to_pylist()
            )
            assert nested == ["v", "w", "x"]

            names, rows = duckdb_rows(settings, NAMESPACE, SPIKE_TABLE, ORDER_COLUMN)
            assert names == list(EVOLVED_COLUMNS)
            assert [_comparable(row) for row in rows] == _expected_rows()

            state_text = _state_text(tmp_path)
            for secret in _secrets(settings):
                assert secret not in caplog.text
                assert secret not in state_text
            for credential in _non_warehouse_credentials(settings):
                assert credential not in caplog.text
                assert credential not in state_text
            assert "telemetry.scalevector.ai" not in caplog.text
        finally:
            purge_spike_namespace(
                built.catalog,
                s3,
                bucket,
                NAMESPACE,
                [location_prefix] if location_prefix is not None else [],
            )

        assert not built.catalog.namespace_exists(NAMESPACE)
        if location_prefix is not None:
            assert list_keys(s3, bucket, location_prefix) == []
    finally:
        s3.close()
        built.catalog.close()
