"""Raw Iceberg destination contract: naming, evolution, timestamps, redaction."""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast

import dlt
import pyarrow as pa
import pytest
from dlt.common.runtime import run_context
from pyiceberg.io.pyarrow import schema_to_pyarrow
from tests.ingest.fakes import FakeCatalog

from canadian_buildings.ingest.adapters import AdapterBatch
from canadian_buildings.ingest.envelope import EnvelopeContext
from canadian_buildings.ingest.errors import (
    DestinationError,
    EnvelopeCollisionError,
    IngestConfigError,
)
from canadian_buildings.ingest.iceberg_destination import (
    INGEST_NAMESPACE,
    RawIcebergDestination,
    align_to_schema,
    arrow_from_items,
    build_raw_iceberg_destination,
    default_pipelines_dir,
    resolve_pipelines_dir,
    validate_raw_table,
    write_rows,
)
from canadian_buildings.lakehouse.settings import LakehouseSettings

FIXED_TIME = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
SOURCE_URL = "https://example.invalid/permits.csv"


def _envelope(**overrides: Any) -> EnvelopeContext:
    values: dict[str, Any] = {
        "ingested_at": FIXED_TIME,
        "source_url": SOURCE_URL,
        "source_id": "toronto_building_permits",
        "batch_id": "batch-test",
        "city": "toronto",
        "data_origin": "synthetic",
    }
    values.update(overrides)
    return EnvelopeContext(**values)


def _destination(settings: LakehouseSettings, catalog: FakeCatalog) -> RawIcebergDestination:
    return build_raw_iceberg_destination(settings, catalog_factory=cast(Any, lambda _: catalog))


def _write(
    destination: RawIcebergDestination,
    rows: list[dict[str, Any]],
    tmp_path: Path,
    *,
    table_name: str = "permits_raw",
    pipeline_name: str = "track_a_test",
    envelope: EnvelopeContext | None = None,
    source_url: str = SOURCE_URL,
) -> int:
    return write_rows(
        destination,
        [AdapterBatch(source_url=source_url, rows=rows)],
        table_name=table_name,
        envelope=envelope if envelope is not None else _envelope(),
        pipelines_dir=tmp_path / "pipelines",
        pipeline_name=pipeline_name,
    )


def test_pipeline_writes_verbatim_columns_and_no_dlt_bookkeeping(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    catalog = FakeCatalog()
    destination = _destination(settings, catalog)
    rows = [
        {
            "PERMIT_NUM": "26 000001 BLD",
            "ApplicationDate": date(2026, 1, 15),
            "EST_CONST_COST": "50,000",
            "nested": {"k": "v"},
            "source_id": "upstream-odoo-1",
        }
    ]

    count = _write(destination, rows, tmp_path)

    assert count == 1
    assert [identifier for identifier, _ in catalog.created] == [f"{INGEST_NAMESPACE}.permits_raw"]
    assert catalog.list_tables(INGEST_NAMESPACE) == [(INGEST_NAMESPACE, "permits_raw")]
    assert all("landing" not in identifier for identifier, _ in catalog.created)

    table = catalog.tables[f"{INGEST_NAMESPACE}.permits_raw"]
    appended = table.appended[0]
    assert not any(name.startswith("_dlt_") for name in appended.column_names)
    assert set(appended.column_names) == {
        "_ingested_at",
        "_source_url",
        "_source_id",
        "_batch_id",
        "_city",
        "_data_origin",
        "PERMIT_NUM",
        "ApplicationDate",
        "EST_CONST_COST",
        "nested",
        "source_id",
    }
    assert appended.column("PERMIT_NUM").to_pylist() == ["26 000001 BLD"]
    assert appended.column("EST_CONST_COST").to_pylist() == ["50,000"]
    assert appended.column("source_id").to_pylist() == ["upstream-odoo-1"]
    assert appended.column("_source_id").to_pylist() == ["toronto_building_permits"]
    assert appended.column("_city").to_pylist() == ["toronto"]
    assert appended.column("_data_origin").to_pylist() == ["synthetic"]
    assert json.loads(appended.column("nested")[0].as_py()) == {"k": "v"}
    assert appended.schema.field("_ingested_at").type == pa.timestamp("us", tz="UTC")


def test_record_batch_timestamps_are_narrowed_to_microsecond_utc() -> None:
    batch = pa.RecordBatch.from_arrays(
        [pa.array([1_700_000_000_000_000_123], type=pa.timestamp("ns", tz="UTC"))],
        names=["ISSUED_AT"],
    )

    table = arrow_from_items(batch)

    assert table.schema.field("ISSUED_AT").type == pa.timestamp("us", tz="UTC")
    assert table.column("ISSUED_AT").to_pylist() == [datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)]


def test_naive_timestamps_are_treated_as_utc() -> None:
    table = arrow_from_items(
        [{"LOCAL_DATE": datetime(2026, 1, 15, 12, 0)}],
    )

    assert table.schema.field("LOCAL_DATE").type == pa.timestamp("us", tz="UTC")


def test_arrow_from_items_rejects_disagreement_and_empty_batches() -> None:
    with pytest.raises(ValueError, match="disagree on column order"):
        arrow_from_items([{"a": "1"}, {"a": "2", "b": "3"}])
    with pytest.raises(ValueError, match="received no items"):
        arrow_from_items([])


def test_second_batch_evolves_schema_via_union_by_name(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    catalog = FakeCatalog()
    destination = _destination(settings, catalog)

    _write(destination, [{"PERMIT_NUM": "1"}], tmp_path)
    _write(destination, [{"PERMIT_NUM": "2", "PERMIT_STATUS": "Issued"}], tmp_path)

    table = catalog.tables[f"{INGEST_NAMESPACE}.permits_raw"]
    assert len(catalog.created) == 1
    assert len(table.schema_updates) == 1
    assert "PERMIT_STATUS" in table.arrow_schema.names
    assert table.appended[1].column("PERMIT_STATUS").to_pylist() == ["Issued"]


def test_sparse_batch_is_null_padded_in_target_order(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    catalog = FakeCatalog()
    destination = _destination(settings, catalog)

    _write(destination, [{"PERMIT_NUM": "1"}], tmp_path)
    _write(destination, [{"PERMIT_NUM": "2", "PERMIT_STATUS": "Issued"}], tmp_path)
    _write(destination, [{"PERMIT_NUM": "3"}], tmp_path)

    table = catalog.tables[f"{INGEST_NAMESPACE}.permits_raw"]
    sparse = table.appended[-1]
    assert sparse.column("PERMIT_STATUS").to_pylist() == [None]
    assert sparse.column_names == schema_to_pyarrow(table.schema()).names
    assert sparse.column("PERMIT_NUM").to_pylist() == ["3"]


def test_align_to_schema_pads_missing_and_rejects_unexpected_columns() -> None:
    target = pa.schema([("PERMIT_NUM", pa.string()), ("PERMIT_STATUS", pa.string())])

    aligned = align_to_schema(pa.table({"PERMIT_NUM": ["1"]}), target)
    assert aligned.column_names == ["PERMIT_NUM", "PERMIT_STATUS"]
    assert aligned.column("PERMIT_STATUS").to_pylist() == [None]

    with pytest.raises(ValueError, match="absent from the Iceberg table"):
        align_to_schema(pa.table({"PERMIT_NUM": ["1"], "EXTRA": ["x"]}), target)


def test_destination_callable_error_is_redacted(settings: LakehouseSettings) -> None:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()
    catalog = FakeCatalog()
    destination = _destination(settings, catalog)
    table_schema = cast(Any, {"name": "permits_raw"})

    destination.write_batch([{"PERMIT_NUM": "1"}], table_schema)
    table = catalog.tables[f"{INGEST_NAMESPACE}.permits_raw"]
    table.fail_append = RuntimeError(f"lakekeeper rejected {secret}")

    with pytest.raises(DestinationError) as exc_info:
        destination.write_batch([{"PERMIT_NUM": "2"}], table_schema)

    message = str(exc_info.value)
    assert "***" in message
    assert secret not in message
    assert exc_info.value.__context__ is None


def test_identifier_is_namespaced(settings: LakehouseSettings) -> None:
    catalog = FakeCatalog()
    destination = _destination(settings, catalog)

    assert destination.identifier("permits_raw") == f"{INGEST_NAMESPACE}.permits_raw"


@pytest.mark.parametrize(
    "table_name",
    ["other.permits_raw", "permits_raw__child", "permits.raw__child"],
)
def test_dotted_and_child_table_names_are_rejected(table_name: str) -> None:
    with pytest.raises(DestinationError, match="invalid raw table identifier"):
        validate_raw_table(INGEST_NAMESPACE, table_name)


def test_valid_raw_table_identifier() -> None:
    assert validate_raw_table(INGEST_NAMESPACE, "permits_raw") == (
        f"{INGEST_NAMESPACE}.permits_raw"
    )
    with pytest.raises(DestinationError, match="must not be empty"):
        validate_raw_table("", "permits_raw")


def test_catalog_error_is_redacted(settings: LakehouseSettings) -> None:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()

    def raising(_: LakehouseSettings) -> FakeCatalog:
        raise RuntimeError(f"lakekeeper rejected {secret}")

    with pytest.raises(DestinationError) as exc_info:
        build_raw_iceberg_destination(settings, catalog_factory=cast(Any, raising))

    message = str(exc_info.value)
    assert secret not in message
    assert "***" in message
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__context__ is None


def test_append_error_is_redacted_and_state_is_secret_free(
    settings: LakehouseSettings,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()
    catalog = FakeCatalog()
    destination = _destination(settings, catalog)

    # Create the table with a healthy batch first, then poison the append.
    _write(destination, [{"PERMIT_NUM": "1"}], tmp_path)
    table = catalog.tables[f"{INGEST_NAMESPACE}.permits_raw"]
    table.fail_append = RuntimeError(f"lakekeeper rejected {secret}")
    caplog.set_level(logging.DEBUG)

    with pytest.raises(DestinationError) as exc_info:
        _write(destination, [{"PERMIT_NUM": "2"}], tmp_path)

    message = str(exc_info.value)
    assert secret not in message
    assert "***" in message
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__context__ is None
    assert secret not in caplog.text
    for path in (tmp_path / "pipelines").rglob("*"):
        if path.is_file():
            assert secret not in path.read_bytes().decode("utf-8", errors="ignore")


def test_lazy_generator_value_error_preserves_leaf_type_and_detail(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()
    catalog = FakeCatalog()
    destination = _destination(settings, catalog)

    def rows() -> Any:
        yield {"PERMIT_NUM": "1"}
        raise ValueError(f"bad row {secret}")

    with pytest.raises(DestinationError) as exc_info:
        write_rows(
            destination,
            [AdapterBatch(source_url=SOURCE_URL, rows=rows())],
            table_name="permits_raw",
            envelope=_envelope(),
            pipelines_dir=tmp_path / "pipelines",
            pipeline_name="track_a_value_error",
        )

    message = str(exc_info.value)
    assert "ValueError" in message
    assert "bad row ***" in message
    assert secret not in message
    assert exc_info.value.__context__ is None


def test_lazy_batch_generator_collision_surfaces_as_envelope_error(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    catalog = FakeCatalog()
    destination = _destination(settings, catalog)

    def rows() -> Any:
        yield {"PERMIT_NUM": "1"}
        yield {"PERMIT_NUM": "2", "_source_id": "upstream-collision"}

    with pytest.raises(EnvelopeCollisionError, match="_source_id") as exc_info:
        write_rows(
            destination,
            [AdapterBatch(source_url=SOURCE_URL, rows=rows())],
            table_name="permits_raw",
            envelope=_envelope(),
            pipelines_dir=tmp_path / "pipelines",
            pipeline_name="track_a_collision",
        )

    assert exc_info.value.__cause__ is None
    assert exc_info.value.__context__ is None
    assert catalog.tables == {} or all(not table.appended for table in catalog.tables.values())


def test_failed_run_then_healthy_run_recovers(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    catalog = FakeCatalog()
    destination = _destination(settings, catalog)
    _write(destination, [{"PERMIT_NUM": "0"}], tmp_path)
    table = catalog.tables[f"{INGEST_NAMESPACE}.permits_raw"]
    table.fail_append = RuntimeError("boom")

    with pytest.raises(DestinationError):
        _write(destination, [{"PERMIT_NUM": "1"}], tmp_path)

    assert [batch.column("PERMIT_NUM").to_pylist() for batch in table.appended] == [["0"]]
    table.fail_append = None

    count = _write(destination, [{"PERMIT_NUM": "2"}], tmp_path)

    assert count == 1
    assert [batch.column("PERMIT_NUM").to_pylist() for batch in table.appended] == [["0"], ["2"]]
    pipeline = dlt.pipeline(
        pipeline_name="track_a_test",
        destination=destination.destination,
        dataset_name=destination.namespace,
        pipelines_dir=str(tmp_path / "pipelines"),
    )
    assert pipeline.has_pending_data is False


def test_federal_rows_keep_a_nullable_city_column(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    catalog = FakeCatalog()
    destination = _destination(settings, catalog)
    envelope = _envelope(
        source_id="statcan_odb_v3_on",
        city=None,
        source_url="https://example.invalid/ODB_v3_ON_1.zip",
        data_origin="synthetic",
    )

    count = _write(
        destination,
        [{"id": "0" * 32, "csduid": "3520005"}],
        tmp_path,
        table_name="statcan_odb_raw",
        pipeline_name="track_a_statcan_odb",
        envelope=envelope,
        source_url="https://example.invalid/ODB_v3_ON_1.zip",
    )

    assert count == 1
    appended = catalog.tables[f"{INGEST_NAMESPACE}.statcan_odb_raw"].appended[0]
    city = appended.schema.field("_city")
    assert pa.types.is_string(city.type)
    assert city.nullable is True
    assert appended.column("_city").to_pylist() == [None]
    assert appended.schema.field("_ingested_at").type == pa.timestamp("us", tz="UTC")


def test_default_pipelines_dir_is_outside_repo(tmp_path: Path, repo_root: Path) -> None:
    resolved = default_pipelines_dir({"XDG_CACHE_HOME": str(tmp_path)})

    assert resolved == tmp_path / "canadian-buildings" / "dlt-pipelines"
    assert not resolved.is_relative_to(repo_root)
    assert default_pipelines_dir({"CANADIAN_BUILDINGS_PIPELINES_DIR": str(tmp_path / "p")}) == (
        tmp_path / "p"
    )


def test_in_repo_pipelines_dir_is_rejected(tmp_path: Path, repo_root: Path) -> None:
    with pytest.raises(IngestConfigError, match="outside the repository"):
        resolve_pipelines_dir(repo_root / "dlt-state")
    with pytest.raises(IngestConfigError, match="outside the repository"):
        default_pipelines_dir({"CANADIAN_BUILDINGS_PIPELINES_DIR": str(repo_root)})
    assert resolve_pipelines_dir(tmp_path / "state") == tmp_path / "state"


def test_telemetry_is_forced_off_and_no_socket_is_opened(
    settings: LakehouseSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    no_network: list[str],
) -> None:
    monkeypatch.delenv("DLT_DATA_DIR", raising=False)
    monkeypatch.delenv("DLT_PROJECT_DIR", raising=False)
    monkeypatch.delenv("DLT_LOCAL_DIR", raising=False)
    monkeypatch.setenv("RUNTIME__DLTHUB_TELEMETRY", "true")
    run_context.active().reset_config()
    assert run_context.active().runtime_config.dlthub_telemetry is True
    caplog.set_level(logging.DEBUG)

    catalog = FakeCatalog()
    destination = _destination(settings, catalog)
    _write(destination, [{"PERMIT_NUM": "1"}], tmp_path)

    assert os.environ["RUNTIME__DLTHUB_TELEMETRY"] == "false"
    assert run_context.active().runtime_config.dlthub_telemetry is False
    assert no_network == []
    assert "telemetry.scalevector.ai" not in caplog.text


def test_state_is_isolated_between_pipeline_directories(
    settings: LakehouseSettings,
    tmp_path: Path,
    repo_root: Path,
) -> None:
    catalog = FakeCatalog()
    destination = _destination(settings, catalog)

    _write(destination, [{"PERMIT_NUM": "1"}], tmp_path)
    first_state = tmp_path / "pipelines"
    second_state = tmp_path / "second-pipelines"
    write_rows(
        destination,
        [AdapterBatch(source_url=SOURCE_URL, rows=[{"PERMIT_NUM": "2"}])],
        table_name="permits_raw",
        envelope=_envelope(),
        pipelines_dir=second_state,
        pipeline_name="track_a_test",
    )

    assert (first_state / "track_a_test" / "state.json").is_file()
    assert (second_state / "track_a_test" / "state.json").is_file()
    assert Path(run_context.active().data_dir) == second_state / ".dlt-data"
    assert Path(run_context.active().local_dir) == second_state / ".dlt-project"
    assert not (repo_root / ".dlt").exists()
    assert [
        batch.column("PERMIT_NUM").to_pylist()
        for batch in catalog.tables[f"{INGEST_NAMESPACE}.permits_raw"].appended
    ] == [["1"], ["2"]]


@pytest.mark.parametrize(
    "table_name",
    ["other.permits_raw", "permits_raw__child"],
)
def test_write_rows_rejects_invalid_table_name_before_any_state(
    settings: LakehouseSettings,
    tmp_path: Path,
    table_name: str,
) -> None:
    catalog = FakeCatalog()
    destination = _destination(settings, catalog)
    pipelines_dir = tmp_path / "pipelines"

    with pytest.raises(DestinationError, match="invalid raw table identifier"):
        write_rows(
            destination,
            [],
            table_name=table_name,
            envelope=_envelope(),
            pipelines_dir=pipelines_dir,
            pipeline_name="track_a_invalid",
        )

    assert catalog.tables == {}
    assert not pipelines_dir.exists()


def test_write_rows_requires_an_envelope(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    catalog = FakeCatalog()
    destination = _destination(settings, catalog)

    with pytest.raises(TypeError):
        cast(Any, write_rows)(
            destination,
            [AdapterBatch(source_url=SOURCE_URL, rows=[{"a": "b"}])],
            table_name="permits_raw",
            pipelines_dir=tmp_path / "pipelines",
            pipeline_name="track_a_test",
        )
