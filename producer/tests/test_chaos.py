"""Tests for the offline chaos transforms."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from producer.chaos import (
    CHAOS_ORIGIN,
    CHAOS_SOURCE_ID,
    apply,
    bad_schema,
    duplicate,
    late_arriving,
)
from producer.generator import SOURCE_ID_BACKFILL, generate, to_json

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_duplicate_appends_tagged_copies() -> None:
    records = generate(count=3, seed=1)
    result = duplicate(records, index=1, copies=2)
    assert len(result) == 5
    assert [record["_data_origin"] for record in result[:3]] == ["synthetic"] * 3
    assert all(record["_data_origin"] == CHAOS_ORIGIN for record in result[3:])
    assert all(record["_source_id"] == CHAOS_SOURCE_ID for record in result[3:])
    assert all(record["_chaos_mode"] == "duplicate" for record in result[3:])
    # A duplicate must keep the original key so dedup/MERGE logic is exercised.
    assert [record["transaction_id"] for record in result[3:]] == [records[1]["transaction_id"]] * 2


def test_duplicate_accepts_records_without_transaction_id() -> None:
    result = duplicate([{"a": 1}], copies=1)
    assert result[0] == {"a": 1}
    assert result[1]["a"] == 1
    assert result[1]["_chaos_mode"] == "duplicate"


def test_late_arriving_shifts_event_ts_backward() -> None:
    records = generate(count=2, seed=2)
    original_ts = datetime.fromisoformat(str(records[0]["event_ts"]).replace("Z", "+00:00"))
    result = late_arriving(records, index=0, delay_seconds=7200)
    shifted_ts = datetime.fromisoformat(str(result[0]["event_ts"]).replace("Z", "+00:00"))
    assert (original_ts - shifted_ts).total_seconds() == 7200
    assert result[0]["_data_origin"] == CHAOS_ORIGIN
    assert result[0]["_chaos_mode"] == "late-arriving"


def test_bad_schema_breaks_field_type() -> None:
    records = generate(count=1, seed=3)
    result = bad_schema(records, index=0, field="sale_price_cad")
    assert result[0]["sale_price_cad"] == "INVALID_TYPE"
    assert result[0]["_data_origin"] == CHAOS_ORIGIN
    assert result[0]["_chaos_mode"] == "bad-schema"


def test_bad_schema_flips_string_field_to_number() -> None:
    records = generate(count=1, seed=3)
    result = bad_schema(records, index=0, field="status")
    assert result[0]["status"] == -999
    assert result[0]["_chaos_mode"] == "bad-schema"


def test_bad_schema_rejects_unknown_field() -> None:
    with pytest.raises(KeyError):
        bad_schema(generate(count=1), field="not_a_field")


def test_transforms_do_not_mutate_input() -> None:
    records = generate(count=2, seed=4)
    snapshot = json.loads(to_json(records))
    duplicate(records, index=0)
    late_arriving(records, index=0)
    bad_schema(records, index=0)
    assert records == snapshot


def test_chaos_preserves_backfill_source_id_for_untouched_records() -> None:
    records = generate(count=2, seed=1, source_id=SOURCE_ID_BACKFILL)
    result = late_arriving(records, index=1)
    assert result[0]["_source_id"] == SOURCE_ID_BACKFILL
    assert result[1]["_source_id"] == CHAOS_SOURCE_ID


@pytest.mark.parametrize("index", [0, -1, 99])
def test_transforms_validate_index(index: int) -> None:
    records = generate(count=2, seed=5)
    if index < 0 or index >= len(records):
        with pytest.raises(ValueError, match="is out of range"):
            apply(records, "duplicate", index=index)
    else:
        assert len(apply(records, "duplicate", index=index)) == 3


def test_empty_input_is_rejected() -> None:
    with pytest.raises(ValueError, match="empty record list"):
        duplicate([])


def test_apply_dispatches_each_mode() -> None:
    records = generate(count=2, seed=6)
    assert len(apply(records, "duplicate")) == 3
    assert apply(records, "late-arriving")[0]["_chaos_mode"] == "late-arriving"
    assert apply(records, "bad-schema")[0]["sale_price_cad"] == "INVALID_TYPE"


def test_cli_round_trip(tmp_path: Path) -> None:
    source = tmp_path / "records.json"
    source.write_text(to_json(generate(count=3, seed=7)), encoding="utf-8")
    out = tmp_path / "chaos.json"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "producer.chaos",
            "--input",
            str(source),
            "--mode",
            "bad-schema",
            "--index",
            "2",
            "--out",
            str(out),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload[2]["sale_price_cad"] == "INVALID_TYPE"
    assert payload[2]["_data_origin"] == CHAOS_ORIGIN
