"""Live Iceberg round-trip through Lakekeeper, Garage, PyIceberg, and DuckDB."""

from __future__ import annotations

import contextlib
import secrets
import time
from collections.abc import Iterable
from typing import Any, Final
from urllib.parse import urlparse

import pyarrow as pa
import pytest
from pyiceberg.catalog import Catalog
from pyiceberg.exceptions import NoSuchNamespaceError, NoSuchTableError
from pyiceberg.expressions import EqualTo, Reference
from pyiceberg.table import Table

from canadian_buildings.config.loader import load_ingestion_config
from canadian_buildings.config.projection import project_dim_data_sources
from canadian_buildings.lakehouse.clients import (
    DUCKDB_CATALOG_ALIAS,
    get_duckdb_connection,
    get_iceberg_catalog,
    get_s3_client,
)
from canadian_buildings.lakehouse.settings import LakehouseSettings

pytestmark = [pytest.mark.infra, pytest.mark.infra_storage]

NAMESPACE: Final = "smoke_test"
TABLE_NAME: Final = "dim_data_sources"
IDENTIFIER: Final = f"{NAMESPACE}.{TABLE_NAME}"
PURGE_TIMEOUT_SECONDS: Final = 10.0
PURGE_POLL_SECONDS: Final = 0.25
COLUMNS: Final = (
    "source_id",
    "jurisdiction_name",
    "provider_name",
    "dataset_name",
    "adapter_type",
    "source_url",
    "license_id",
    "license_name",
    "license_url",
    "attribution_required",
    "attribution_text",
    "indicate_changes_required",
    "is_active",
    "jurisdiction_level",
    "csduid",
)
SCHEMA: Final = pa.schema(
    [
        ("source_id", pa.string()),
        ("jurisdiction_name", pa.string()),
        ("provider_name", pa.string()),
        ("dataset_name", pa.string()),
        ("adapter_type", pa.string()),
        ("source_url", pa.string()),
        ("license_id", pa.string()),
        ("license_name", pa.string()),
        ("license_url", pa.string()),
        ("attribution_required", pa.bool_()),
        ("attribution_text", pa.string()),
        ("indicate_changes_required", pa.bool_()),
        ("is_active", pa.bool_()),
        ("jurisdiction_level", pa.string()),
        ("csduid", pa.string()),
    ]
)


def _rows() -> list[dict[str, Any]]:
    return [
        row.model_dump(mode="json") for row in project_dim_data_sources(load_ingestion_config())
    ]


def _arrow(rows: list[dict[str, Any]]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=SCHEMA)


def _ordered_rows(rows: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    ordered = sorted(rows, key=lambda row: row["source_id"])
    return [tuple(row[column] for column in COLUMNS) for row in ordered]


def _scan_rows(table: Table, snapshot_id: int | None = None) -> list[tuple[Any, ...]]:
    scan = table.scan(snapshot_id=snapshot_id) if snapshot_id is not None else table.scan()
    arrow = scan.to_arrow().select(COLUMNS)
    return [
        tuple(row[column] for column in COLUMNS)
        for row in sorted(arrow.to_pylist(), key=lambda row: row["source_id"])
    ]


def _duckdb_rows(settings: LakehouseSettings) -> list[tuple[Any, ...]]:
    connection = get_duckdb_connection(settings)
    try:
        columns = ", ".join(COLUMNS)
        query = (
            f"SELECT {columns} FROM {DUCKDB_CATALOG_ALIAS}.{NAMESPACE}.{TABLE_NAME} "
            "ORDER BY source_id"
        )
        return [tuple(row) for row in connection.execute(query).fetchall()]
    finally:
        connection.close()


def _prefix(location: str) -> str:
    parsed = urlparse(location)
    assert parsed.scheme == "s3"
    prefix = parsed.path.strip("/")
    assert prefix
    return f"{prefix}/"


def _secret_matches(catalog: Catalog, settings: LakehouseSettings) -> bool:
    return secrets.compare_digest(
        catalog.properties["s3.secret-access-key"],
        settings.warehouse_rw.secret_access_key.get_secret_value(),
    )


def _list_keys(client: Any, bucket: str, prefix: str) -> list[str]:
    keys: list[str] = []
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for item in page.get("Contents", []):
            key = item.get("Key")
            if isinstance(key, str):
                keys.append(key)
    return keys


def _wait_for_empty_prefix(
    client: Any,
    bucket: str,
    prefix: str,
    timeout_seconds: float = PURGE_TIMEOUT_SECONDS,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if not _list_keys(client, bucket, prefix):
            return
        time.sleep(PURGE_POLL_SECONDS)


def _purge_prefix(client: Any, bucket: str, prefix: str) -> None:
    for key in _list_keys(client, bucket, prefix):
        client.delete_object(Bucket=bucket, Key=key)


def _cleanup_namespace(
    catalog: Catalog,
    client: Any,
    bucket: str,
    extra_prefixes: Iterable[str] = (),
) -> None:
    prefixes = list(extra_prefixes)
    if catalog.namespace_exists(NAMESPACE):
        try:
            tables = catalog.list_tables(NAMESPACE)
        except NoSuchNamespaceError:
            tables = []
        for identifier in tables:
            try:
                table = catalog.load_table(identifier)
                prefixes.append(_prefix(table.location()))
            except NoSuchTableError:
                pass
            with contextlib.suppress(NoSuchTableError):
                catalog.purge_table(identifier)
        with contextlib.suppress(NoSuchNamespaceError):
            catalog.drop_namespace(NAMESPACE)

    for prefix in dict.fromkeys(prefixes):
        _wait_for_empty_prefix(client, bucket, prefix)
        _purge_prefix(client, bucket, prefix)


def test_iceberg_roundtrip_through_lakekeeper_and_duckdb(
    lakehouse_settings: LakehouseSettings,
) -> None:
    catalog = get_iceberg_catalog(lakehouse_settings)
    s3 = get_s3_client("warehouse_rw", lakehouse_settings)
    bucket = lakehouse_settings.buckets.warehouse
    prefix: str | None = None

    try:
        try:
            assert catalog.properties["s3.endpoint"] == lakehouse_settings.s3_endpoint
            assert catalog.properties["s3.region"] == lakehouse_settings.s3_region
            assert (
                catalog.properties["s3.access-key-id"]
                == lakehouse_settings.warehouse_rw.access_key_id
            )
            assert _secret_matches(catalog, lakehouse_settings), (
                "catalog s3.secret-access-key did not match warehouse_rw"
            )

            _cleanup_namespace(catalog, s3, bucket)
            assert not catalog.namespace_exists(NAMESPACE)

            rows = _rows()
            assert len(rows) >= 3
            split = len(rows) // 2
            batch_1 = rows[:split]
            batch_2 = rows[split:]
            deleted = batch_1[0]

            catalog.create_namespace(NAMESPACE)
            table = catalog.create_table(IDENTIFIER, schema=SCHEMA)
            prefix = _prefix(table.location())
            assert urlparse(table.location()).netloc == bucket

            table.append(_arrow(batch_1))
            table.refresh()
            snapshot_1 = table.current_snapshot()
            assert snapshot_1 is not None

            table.append(_arrow(batch_2))
            table.refresh()
            snapshot_2 = table.current_snapshot()
            assert snapshot_2 is not None

            table.delete(EqualTo(term=Reference("source_id"), value=deleted["source_id"]))
            table.refresh()
            snapshot_3 = table.current_snapshot()
            assert snapshot_3 is not None

            assert len(table.snapshots()) == 3
            snapshot_ids = {
                snapshot_1.snapshot_id,
                snapshot_2.snapshot_id,
                snapshot_3.snapshot_id,
            }
            assert len(snapshot_ids) == 3

            assert _scan_rows(table, snapshot_1.snapshot_id) == _ordered_rows(batch_1)
            assert _scan_rows(table, snapshot_2.snapshot_id) == _ordered_rows(batch_1 + batch_2)

            expected_current = [
                row for row in batch_1 + batch_2 if row["source_id"] != deleted["source_id"]
            ]
            assert _scan_rows(table) == _ordered_rows(expected_current)

            keys = _list_keys(s3, bucket, prefix)
            assert any(key.endswith(".parquet") for key in keys)
            assert any(key.endswith(".metadata.json") for key in keys)

            assert _duckdb_rows(lakehouse_settings) == _ordered_rows(expected_current)
        finally:
            _cleanup_namespace(catalog, s3, bucket, [prefix] if prefix is not None else [])

        assert not catalog.namespace_exists(NAMESPACE)
        if prefix is not None:
            assert _list_keys(s3, bucket, prefix) == []
    finally:
        s3.close()
        catalog.close()
