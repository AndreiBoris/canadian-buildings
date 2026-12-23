"""Tests for the typed Zstd Parquet backfill writer."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from producer.backfill import (
    ENCUMBRANCES_TYPE,
    build_table,
    write_parquet,
)
from producer.chaos import bad_schema, duplicate, late_arriving
from producer.errors import BackfillError, OutputError
from producer.generator import SOURCE_ID_BACKFILL, generate


def _has_null_type(data_type: pa.DataType) -> bool:
    if pa.types.is_null(data_type):
        return True
    if pa.types.is_list(data_type):
        return _has_null_type(cast(pa.ListType, data_type).value_type)
    if pa.types.is_struct(data_type):
        return any(_has_null_type(field.type) for field in cast(pa.StructType, data_type))
    return False


def _records(count: int = 5, seed: int = 42) -> list[dict[str, object]]:
    return generate(count=count, seed=seed, source_id=SOURCE_ID_BACKFILL)


def test_clean_backfill_schema_is_fully_typed() -> None:
    table = build_table(_records())
    schema = table.schema

    assert not any(_has_null_type(field.type) for field in schema)
    assert schema.field("encumbrances").type == ENCUMBRANCES_TYPE
    assert pa.types.is_string(schema.field("deed_covenants_or_notes").type)
    assert pa.types.is_string(schema.field("_chaos_mode").type)
    assert pa.types.is_string(schema.field("event_ts").type)
    assert table.num_rows == 5
    assert {row["_source_id"] for row in table.to_pylist()} == {"producer_backfill"}


def test_backfill_hardens_nested_null_amount_cad() -> None:
    records = _records(count=1)
    records[0]["encumbrances"] = [
        {"type": "mortgage", "holder": "Example Bank Inc.", "amount_cad": None}
    ]

    table = build_table(records)
    encumbrances = table.schema.field("encumbrances").type

    assert encumbrances == ENCUMBRANCES_TYPE
    assert not _has_null_type(encumbrances)
    assert table.to_pylist()[0]["encumbrances"][0]["amount_cad"] is None


def test_parquet_uses_zstd_compression(tmp_path: Path) -> None:
    output = tmp_path / "backfill.parquet"
    assert write_parquet(_records(), output) == 5

    parquet = pq.ParquetFile(output)
    for row_group in range(parquet.metadata.num_row_groups):
        for column in range(parquet.metadata.num_columns):
            assert parquet.metadata.row_group(row_group).column(column).compression == "ZSTD"


def test_backfill_is_byte_deterministic(tmp_path: Path) -> None:
    first = tmp_path / "first.parquet"
    second = tmp_path / "second.parquet"
    write_parquet(_records(), first)
    write_parquet(_records(), second)
    assert first.read_bytes() == second.read_bytes()


def test_backfill_row_count_matches_count(tmp_path: Path) -> None:
    output = tmp_path / "backfill.parquet"
    assert write_parquet(_records(count=3), output) == 3
    assert pq.read_table(output).num_rows == 3


def test_backfill_overwrites_existing_file_atomically(tmp_path: Path) -> None:
    output = tmp_path / "backfill.parquet"
    output.write_text("sentinel", encoding="utf-8")

    write_parquet(_records(count=2), output)

    assert pq.read_table(output).num_rows == 2
    assert list(tmp_path.glob(".*.tmp")) == []


def test_backfill_mixed_type_fails_closed(tmp_path: Path) -> None:
    records = bad_schema(_records(), index=0)
    output = tmp_path / "backfill.parquet"

    with pytest.raises(BackfillError, match="uniform column type"):
        write_parquet(records, output)

    assert not output.exists()
    assert list(tmp_path.glob(".*.tmp")) == []


def test_backfill_uniform_bad_schema_writes(tmp_path: Path) -> None:
    records = bad_schema(_records(count=1), index=0)
    output = tmp_path / "backfill.parquet"

    assert write_parquet(records, output) == 1
    table = pq.read_table(output)
    assert pa.types.is_string(table.schema.field("sale_price_cad").type)
    assert pa.types.is_string(table.schema.field("_chaos_mode").type)
    row = table.to_pylist()[0]
    assert row["_data_origin"] == "chaos"
    assert row["_source_id"] == "chaos_injector"
    assert row["_chaos_mode"] == "bad-schema"


def test_backfill_duplicate_and_late_arriving(tmp_path: Path) -> None:
    duplicated = tmp_path / "duplicate.parquet"
    assert write_parquet(duplicate(_records(count=2), index=0), duplicated) == 3
    duplicate_rows = pq.read_table(duplicated).to_pylist()
    assert [row["_source_id"] for row in duplicate_rows] == [
        "producer_backfill",
        "producer_backfill",
        "chaos_injector",
    ]

    late = tmp_path / "late.parquet"
    late_records = late_arriving(_records(count=2), index=0, delay_seconds=7200)
    assert write_parquet(late_records, late) == 2
    late_rows = pq.read_table(late).to_pylist()
    assert late_rows[0]["_source_id"] == "chaos_injector"
    assert late_rows[0]["_chaos_mode"] == "late-arriving"


def test_backfill_output_io_error(tmp_path: Path) -> None:
    missing_parent = tmp_path / "missing" / "backfill.parquet"
    with pytest.raises(OutputError, match="cannot write backfill output"):
        write_parquet(_records(count=1), missing_parent)

    directory = tmp_path / "directory"
    directory.mkdir()
    with pytest.raises(OutputError, match="cannot write backfill output"):
        write_parquet(_records(count=1), directory)

    assert directory.is_dir()
    assert list(tmp_path.glob(".*.tmp")) == []
