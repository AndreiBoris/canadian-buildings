"""Offline contract for dlt's direct naming and flat-record behaviour.

These tests use an in-memory ``@dlt.destination`` so they stay independent of the
``dlt[filesystem]`` extra, which cannot be installed: ``s3fs`` pulls
``aiobotocore`` and caps ``botocore<1.43.118`` against the project's
``boto3>=1.44`` pin (see ``docs/roadmap.md`` §12). They prove the payload column
names survive verbatim, nested values do not become child tables, and an appended
column is delivered as a schema evolution without any network access.
"""

from __future__ import annotations

import json
import re
import socket
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast

import dlt
import pyarrow as pa
import pytest
from dlt.common.schema.typing import TTableSchema
from tests.infra import dlt_spike_support
from tests.infra.dlt_spike_support import (
    EVOLVED_COLUMN,
    EVOLVED_COLUMNS,
    EVOLVED_ROWS,
    SPIKE_COLUMNS,
    SPIKE_ROWS,
    SPIKE_TABLE,
    align_to_schema,
    arrow_from_items,
    build_iceberg_destination,
)

from canadian_buildings.lakehouse.settings import LakehouseSettings, ScopedKey

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE_RE = re.compile(r"\b(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b")
SYNTHETIC_MARKERS = ("FAKE", "SAMPLE", "EXAMPLE", "PLACEHOLDER", "FICTIONAL")
UNREALISTIC_HEADER_RE = re.compile(r"[\s()\[\]{}/\\]")


@dataclass(frozen=True)
class CaptureCall:
    """One invocation of the in-memory destination."""

    table_name: str
    columns: tuple[str, ...]
    items: Any


class CaptureDestination:
    """In-memory dlt destination that records every batch it receives."""

    def __init__(self) -> None:
        self.calls: list[CaptureCall] = []

    def factory(self, loader_file_format: str | None = None) -> Any:
        def _capture(items: Any, table: TTableSchema) -> None:
            self.calls.append(
                CaptureCall(
                    table_name=str(table["name"]),
                    columns=tuple(table["columns"]),
                    items=items,
                )
            )

        options: dict[str, Any] = {
            "name": "offline_capture",
            "batch_size": 1000,
            "naming_convention": "direct",
            "skip_dlt_columns_and_tables": True,
            "max_table_nesting": 0,
        }
        if loader_file_format is not None:
            options["loader_file_format"] = loader_file_format
        # See dlt_spike_support.build_iceberg_destination: the stub wants a
        # ParamSpec for injected config, which this destination does not use.
        return dlt.destination(**options)(cast(Any, _capture))


def _captured_rows(call: CaptureCall) -> list[dict[str, Any]]:
    """Return a captured batch as dicts regardless of the dlt delivery shape."""
    if isinstance(call.items, pa.RecordBatch):
        return [dict(row) for row in call.items.to_pylist()]
    return [dict(row) for row in call.items]


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """Disable dlt telemetry, isolate its state dirs, and record connect attempts."""
    attempts: list[str] = []
    monkeypatch.setenv("RUNTIME__DLTHUB_TELEMETRY", "false")
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt-data"))
    monkeypatch.setenv("DLT_PROJECT_DIR", str(tmp_path / "dlt-project"))

    def _blocked(kind: str) -> Any:
        def blocked(*args: Any, **kwargs: Any) -> None:
            attempts.append(kind)
            raise AssertionError("network access attempted during an offline dlt test")

        return blocked

    monkeypatch.setattr(socket.socket, "connect", _blocked("connect"))
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked("connect_ex"))
    monkeypatch.setattr(socket, "create_connection", _blocked("create_connection"))
    monkeypatch.setattr(socket, "getaddrinfo", _blocked("getaddrinfo"))
    return attempts


def _run(
    capture: CaptureDestination,
    rows: Any,
    tmp_path: Path,
    pipeline_name: str,
    loader_file_format: str | None = None,
) -> None:
    pipeline = dlt.pipeline(
        pipeline_name=pipeline_name,
        destination=capture.factory(loader_file_format),
        dataset_name="dlt_naming",
        pipelines_dir=str(tmp_path / "pipelines"),
    )
    pipeline.run(dlt.resource(cast(Any, list(rows)), name=SPIKE_TABLE, write_disposition="append"))


def test_network_guard_blocks_connections(no_network: list[str]) -> None:
    with pytest.raises(AssertionError, match="network access attempted"):
        socket.create_connection(("127.0.0.1", 9))
    with pytest.raises(AssertionError, match="network access attempted"):
        socket.getaddrinfo("telemetry.scalevector.ai", 443)
    assert no_network == ["create_connection", "getaddrinfo"]


def test_direct_naming_preserves_portal_columns(
    tmp_path: Path,
    no_network: list[str],
) -> None:
    capture = CaptureDestination()

    _run(capture, SPIKE_ROWS, tmp_path, "dlt_naming_first")

    assert [call.table_name for call in capture.calls] == [SPIKE_TABLE]
    assert capture.calls[0].columns == SPIKE_COLUMNS
    assert _captured_rows(capture.calls[0]) == [dict(row) for row in SPIKE_ROWS]
    assert no_network == []


def test_nested_values_do_not_become_child_tables(
    tmp_path: Path,
    no_network: list[str],
) -> None:
    capture = CaptureDestination()

    _run(capture, SPIKE_ROWS, tmp_path, "dlt_naming_flat")

    assert {call.table_name for call in capture.calls} == {SPIKE_TABLE}
    assert _captured_rows(capture.calls[0])[0]["nested"] == {"k": "v"}
    assert no_network == []


def test_parquet_file_format_delivers_record_batches(
    tmp_path: Path,
    no_network: list[str],
) -> None:
    """The live path declares a file format, so dlt delivers Arrow batches.

    This is the shape that ``build_iceberg_destination`` actually receives; a
    dict-only ``arrow_from_items`` fails here with a column-order error.
    """
    capture = CaptureDestination()

    _run(capture, SPIKE_ROWS, tmp_path, "dlt_naming_parquet", loader_file_format="parquet")

    assert [call.table_name for call in capture.calls] == [SPIKE_TABLE]
    batch = capture.calls[0].items
    assert isinstance(batch, pa.RecordBatch)
    assert arrow_from_items(batch).column_names == list(SPIKE_COLUMNS)

    rows = _captured_rows(capture.calls[0])
    assert json.loads(rows[0]["nested"]) == {"k": "v"}
    assert no_network == []


def test_appended_column_is_delivered_on_second_load(
    tmp_path: Path,
    no_network: list[str],
) -> None:
    capture = CaptureDestination()

    _run(capture, SPIKE_ROWS, tmp_path, "dlt_naming_evolution", loader_file_format="parquet")
    _run(capture, EVOLVED_ROWS, tmp_path, "dlt_naming_evolution", loader_file_format="parquet")

    first, second = capture.calls
    assert isinstance(first.items, pa.RecordBatch)
    assert isinstance(second.items, pa.RecordBatch)
    assert first.columns == SPIKE_COLUMNS
    assert second.columns == EVOLVED_COLUMNS
    assert arrow_from_items(first.items).column_names == list(SPIKE_COLUMNS)
    assert arrow_from_items(second.items).column_names == list(EVOLVED_COLUMNS)
    assert EVOLVED_COLUMN in _captured_rows(second)[0]
    assert no_network == []


def test_characterizes_punctuation_column_naming(
    tmp_path: Path,
    no_network: list[str],
) -> None:
    """Non-gating: record how ``direct`` treats a space/parenthesis header.

    Real portal headers never contain spaces or parentheses, so this documents
    observed behaviour instead of gating the write-path decision.
    """
    capture = CaptureDestination()
    rows = ({"PERMIT_NUM": "26 000009 BLD", "Postal Code (Raw)": "X0X 0X0"},)

    _run(capture, rows, tmp_path, "dlt_naming_punctuation")

    assert capture.calls[0].columns in {
        ("PERMIT_NUM", "Postal Code (Raw)"),
        ("PERMIT_NUM", "postal_code_raw"),
    }
    assert no_network == []


def test_arrow_from_items_keeps_names_and_normalizes_timestamps() -> None:
    items = [
        {
            "PERMIT_NUM": "26 000001 BLD",
            "ISSUED_AT": datetime(2026, 1, 15, 12, 0, tzinfo=UTC),
            "LOCAL_DATE": datetime(2026, 1, 15, 12, 0),
        }
    ]

    table = arrow_from_items(items)

    assert table.column_names == ["PERMIT_NUM", "ISSUED_AT", "LOCAL_DATE"]
    assert table.schema.field("ISSUED_AT").type == pa.timestamp("us", tz="UTC")
    assert table.schema.field("LOCAL_DATE").type == pa.timestamp("us", tz="UTC")


def test_arrow_from_items_accepts_record_batches() -> None:
    batch = pa.RecordBatch.from_pylist(
        [
            {"PERMIT_NUM": "26 000001 BLD", "ApplicationDate": date(2026, 1, 15)},
            {"PERMIT_NUM": "26 000002 BLD", "ApplicationDate": date(2026, 2, 1)},
        ]
    )

    table = arrow_from_items(batch)

    assert table.column_names == ["PERMIT_NUM", "ApplicationDate"]
    assert table.column("ApplicationDate").to_pylist() == [date(2026, 1, 15), date(2026, 2, 1)]


def test_arrow_from_items_truncates_sub_microsecond_nanoseconds() -> None:
    batch = pa.RecordBatch.from_arrays(
        [pa.array([1_700_000_000_000_000_123], type=pa.timestamp("ns", tz="UTC"))],
        names=["ISSUED_AT"],
    )

    table = arrow_from_items(batch)

    assert table.schema.field("ISSUED_AT").type == pa.timestamp("us", tz="UTC")
    assert table.column("ISSUED_AT").to_pylist() == [datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)]


def test_arrow_from_items_rejects_mismatched_columns() -> None:
    with pytest.raises(ValueError, match="disagree on column order"):
        arrow_from_items([{"PERMIT_NUM": "1"}, {"PERMIT_NUM": "2", "EXTRA": "x"}])


def test_arrow_from_items_rejects_empty_batch() -> None:
    with pytest.raises(ValueError, match="received no items"):
        arrow_from_items([])


def test_align_to_schema_pads_missing_columns_and_orders_names() -> None:
    target = pa.schema([("PERMIT_NUM", pa.string()), (EVOLVED_COLUMN, pa.string())])
    batch = pa.table({"PERMIT_NUM": ["26 000004 BLD"]})

    aligned = align_to_schema(batch, target)

    assert aligned.column_names == ["PERMIT_NUM", EVOLVED_COLUMN]
    assert aligned.column(EVOLVED_COLUMN).to_pylist() == [None]


def test_align_to_schema_rejects_columns_absent_from_the_table() -> None:
    target = pa.schema([("PERMIT_NUM", pa.string())])
    batch = pa.table({"PERMIT_NUM": ["26 000004 BLD"], "UNEXPECTED": ["x"]})

    with pytest.raises(ValueError, match="absent from the Iceberg table"):
        align_to_schema(batch, target)


def _settings() -> LakehouseSettings:
    return LakehouseSettings(
        landing_rw=ScopedKey(
            access_key_id="GK" + "0" * 24,
            secret_access_key="landing-secret-value",
        ),
        warehouse_rw=ScopedKey(
            access_key_id="GK" + "1" * 24,
            secret_access_key="warehouse-secret-value",
        ),
        serving_rw=ScopedKey(
            access_key_id="GK" + "2" * 24,
            secret_access_key="serving-secret-value",
        ),
    )


def test_destination_errors_are_sanitized(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings()
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()

    def raising_catalog(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"lakekeeper rejected {secret}")

    monkeypatch.setattr(dlt_spike_support, "get_iceberg_catalog", raising_catalog)

    with pytest.raises(RuntimeError) as exc_info:
        build_iceberg_destination(settings, "dlt_spike_offline")

    message = str(exc_info.value)
    assert secret not in message
    assert "***" in message
    assert exc_info.value.__cause__ is None


def test_spike_payload_is_synthetic_and_realistic() -> None:
    rows = [*SPIKE_ROWS, *EVOLVED_ROWS]

    for row in rows:
        assert None not in row.values()
        for column in row:
            if column == "nested":
                continue
            assert not UNREALISTIC_HEADER_RE.search(column), column
        for value in row.values():
            if isinstance(value, str):
                assert not EMAIL_RE.search(value), value
                assert not PHONE_RE.search(value), value
        assert any(marker in str(row["BUILDER_NAME"]).upper() for marker in SYNTHETIC_MARKERS)

    assert set(SPIKE_COLUMNS) == set(SPIKE_ROWS[0])
    assert set(EVOLVED_COLUMNS) == set(EVOLVED_ROWS[0])
