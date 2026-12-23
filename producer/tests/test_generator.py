"""Tests for the deterministic synthetic generator."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from producer.generator import (
    DATA_ORIGIN,
    MAX_COUNT,
    MIN_COUNT,
    SOURCE_ID,
    SOURCE_ID_BACKFILL,
    SOURCE_ID_STREAM,
    STATES,
    generate,
    to_json,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_generate_is_deterministic() -> None:
    assert generate(count=5, seed=7) == generate(count=5, seed=7)


def test_generate_differs_by_seed() -> None:
    assert generate(count=5, seed=7) != generate(count=5, seed=8)


@pytest.mark.parametrize("count", [3, 5])
def test_generate_count_matches_request(count: int) -> None:
    records = generate(count=count, seed=1)
    assert len(records) == count
    assert [record["status"] for record in records] == [
        STATES[i % len(STATES)] for i in range(count)
    ]


@pytest.mark.parametrize("count", [0, -1, MAX_COUNT + 1])
def test_generate_rejects_out_of_range_count(count: int) -> None:
    with pytest.raises(ValueError, match="count must be between"):
        generate(count=count)


def test_generate_accepts_bounds() -> None:
    assert len(generate(count=MIN_COUNT)) == MIN_COUNT
    assert len(generate(count=MAX_COUNT)) == MAX_COUNT


def test_record_shape_matches_core_v1_contract() -> None:
    record = generate(count=1, seed=3)[0]
    assert set(record) == {
        "transaction_id",
        "odb_id",
        "owner_id",
        "status",
        "sale_price_cad",
        "event_ts",
        "grantors",
        "grantees",
        "encumbrances",
        "deed_covenants_or_notes",
        "_data_origin",
        "_source_id",
        "_batch_id",
    }
    assert record["_data_origin"] == DATA_ORIGIN
    assert record["_source_id"] == SOURCE_ID
    assert str(record["owner_id"]).startswith("owner-")
    assert isinstance(record["sale_price_cad"], int)
    for key in ("grantors", "grantees", "encumbrances"):
        assert isinstance(record[key], list)
    grantors = record["grantors"]
    assert isinstance(grantors, list)
    assert grantors
    party = grantors[0]
    assert isinstance(party, dict)
    assert set(party) == {"name", "ownership_pct"}
    assert isinstance(party["ownership_pct"], float)
    grantees = record["grantees"]
    assert isinstance(grantees, list)
    assert grantees
    grantee = grantees[0]
    assert isinstance(grantee, dict)
    assert set(grantee) == {"name", "ownership_pct", "email"}
    assert str(grantee["email"]).endswith("@example.invalid")


def test_generate_is_json_serializable() -> None:
    records = generate(count=5)
    parsed = json.loads(to_json(records))
    assert parsed == records


def test_generate_honors_source_id() -> None:
    assert generate(count=1)[0]["_source_id"] == SOURCE_ID_STREAM
    assert generate(count=1, source_id=SOURCE_ID_BACKFILL)[0]["_source_id"] == "producer_backfill"
    with pytest.raises(ValueError, match="source_id must be non-empty"):
        generate(count=1, source_id=" ")


def test_cli_writes_stdout() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "producer", "--count", "3", "--seed", "9"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert len(json.loads(result.stdout)) == 3


def test_cli_writes_file(tmp_path: Path) -> None:
    out = tmp_path / "records.json"
    result = subprocess.run(
        [sys.executable, "-m", "producer", "--count", "5", "--seed", "9", "--out", str(out)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert len(json.loads(out.read_text(encoding="utf-8"))) == 5


def test_cli_rejects_out_of_range_count() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "producer", "--count", "0"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "count must be between" in result.stderr
