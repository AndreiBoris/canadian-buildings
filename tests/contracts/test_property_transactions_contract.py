"""Contract validation for the property_transactions v1 event shape.

The producer CLI is invoked as a black box over stdout. This keeps the
``TID251`` import boundary intact while letting ``make verify`` catch
producer/contract drift before commit.
"""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from canadian_buildings.config import (
    PROPERTY_TRANSACTIONS_SOURCE_ID,
    PropertyTransactionV1,
    fixture_path,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = REPO_ROOT / "contracts" / "property_transactions.schema.json"
CORE_FIELDS = {
    "transaction_id",
    "odb_id",
    "status",
    "sale_price_cad",
    "grantors",
    "grantees",
    "encumbrances",
    "_data_origin",
    "_batch_id",
}

_MISSING = object()

NEGATIVE_CASES = (
    ("sale-price-type", ("sale_price_cad",), "INVALID_TYPE"),
    ("ownership-pct-high", ("grantors", 0, "ownership_pct"), 101.0),
    ("empty-grantors", ("grantors",), []),
    ("invalid-status", ("status",), "UNKNOWN"),
    ("invalid-data-origin", ("_data_origin",), "unknown"),
    ("negative-amount", ("encumbrances", 0, "amount_cad"), -1),
    ("missing-batch-id", ("_batch_id",), _MISSING),
    ("missing-data-origin", ("_data_origin",), _MISSING),
    ("naive-event-ts", ("event_ts",), "2026-01-01T00:00:00"),
    ("odb-id-format", ("odb_id",), "odb-0001"),
)


def _check_jsonschema(paths: list[Path]) -> subprocess.CompletedProcess[str]:
    tool = shutil.which("check-jsonschema")
    assert tool is not None, "check-jsonschema must be on PATH inside the locked toolchain"
    return subprocess.run(
        [tool, "--schemafile", str(SCHEMA_PATH), *(str(path) for path in paths)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _write_records(records: list[dict[str, Any]], tmp_path: Path, prefix: str) -> list[Path]:
    paths: list[Path] = []
    for index, record in enumerate(records):
        path = tmp_path / f"{prefix}-{index}.json"
        path.write_text(json.dumps(record), encoding="utf-8")
        paths.append(path)
    return paths


def _fixture_records() -> list[dict[str, Any]]:
    path = fixture_path(PROPERTY_TRANSACTIONS_SOURCE_ID)
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _producer_records() -> list[dict[str, Any]]:
    result = subprocess.run(
        [sys.executable, "-m", "producer", "--count", "5", "--seed", "42"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    records = json.loads(result.stdout)
    assert isinstance(records, list)
    return records


def _chaos_records(
    tmp_path: Path, records: list[dict[str, Any]], mode: str
) -> list[dict[str, Any]]:
    source = tmp_path / f"chaos-input-{mode}.json"
    source.write_text(json.dumps(records), encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "producer.chaos",
            "--input",
            str(source),
            "--mode",
            mode,
            "--index",
            "0",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    records = json.loads(result.stdout)
    assert isinstance(records, list)
    return records


def _mutate(record: dict[str, Any], path: tuple[str | int, ...], value: Any) -> None:
    target: Any = record
    for key in path[:-1]:
        target = target[key]
    last = path[-1]
    if value is _MISSING:
        del target[last]
    else:
        target[last] = value


def test_committed_schema_requires_exactly_the_core_fields() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert set(schema["required"]) == CORE_FIELDS
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) >= CORE_FIELDS
    assert "_chaos_mode" in schema["properties"]


def test_fixture_records_validate_against_schema(tmp_path: Path) -> None:
    records = _fixture_records()
    assert 3 <= len(records) <= 5
    for record in records:
        PropertyTransactionV1.model_validate(record)

    result = _check_jsonschema(_write_records(records, tmp_path, "fixture"))
    assert result.returncode == 0, result.stdout + result.stderr


def test_producer_happy_path_validates_against_schema(tmp_path: Path) -> None:
    records = _producer_records()
    for record in records:
        PropertyTransactionV1.model_validate(record)

    result = _check_jsonschema(_write_records(records, tmp_path, "happy"))
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("mode", ["duplicate", "late-arriving"])
def test_valid_chaos_modes_validate_against_schema(tmp_path: Path, mode: str) -> None:
    records = _chaos_records(tmp_path, _producer_records(), mode)
    for record in records:
        PropertyTransactionV1.model_validate(record)

    result = _check_jsonschema(_write_records(records, tmp_path, mode))
    assert result.returncode == 0, result.stdout + result.stderr


def test_bad_schema_output_fails_on_sale_price_cad(tmp_path: Path) -> None:
    records = _chaos_records(tmp_path, _producer_records(), "bad-schema")
    bad_record = records[0]

    with pytest.raises(ValidationError) as exc_info:
        PropertyTransactionV1.model_validate(bad_record)
    assert "sale_price_cad" in str(exc_info.value)

    result = _check_jsonschema([_write_records([bad_record], tmp_path, "bad")[0]])
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "sale_price_cad" in output, output


@pytest.mark.parametrize(
    ("case", "path", "value"),
    NEGATIVE_CASES,
    ids=[case for case, _, _ in NEGATIVE_CASES],
)
def test_schema_rejects_invalid_record(
    case: str, path: tuple[str | int, ...], value: Any, tmp_path: Path
) -> None:
    record = copy.deepcopy(_fixture_records()[1])
    _mutate(record, path, value)
    fragment = str(path[-1])

    with pytest.raises(ValidationError, match=fragment):
        PropertyTransactionV1.model_validate(record)

    result = _check_jsonschema([_write_records([record], tmp_path, case)[0]])
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert fragment in output, output


def test_schema_rejects_missing_core_field() -> None:
    record = dict(_fixture_records()[0])
    del record["transaction_id"]
    with pytest.raises(ValidationError, match="transaction_id"):
        PropertyTransactionV1.model_validate(record)


def test_schema_rejects_missing_data_origin_without_spurious_chaos_error(
    tmp_path: Path,
) -> None:
    record = dict(_fixture_records()[0])
    del record["_data_origin"]

    with pytest.raises(ValidationError, match="_data_origin"):
        PropertyTransactionV1.model_validate(record)

    result = _check_jsonschema([_write_records([record], tmp_path, "missing-origin")[0]])
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "_data_origin" in output, output
    assert "_chaos_mode is a required property" not in output, output


def test_schema_rejects_unknown_field() -> None:
    record = dict(_fixture_records()[0])
    record["unexpected"] = True
    with pytest.raises(ValidationError, match="unexpected"):
        PropertyTransactionV1.model_validate(record)


def test_schema_rejects_unknown_chaos_mode() -> None:
    record = dict(_fixture_records()[0])
    record["_data_origin"] = "chaos_injected"
    record["_chaos_mode"] = "not-a-mode"
    with pytest.raises(ValidationError, match="_chaos_mode"):
        PropertyTransactionV1.model_validate(record)


def test_schema_rejects_chaos_injected_without_chaos_mode(tmp_path: Path) -> None:
    record = dict(_fixture_records()[0])
    record["_data_origin"] = "chaos_injected"
    record.pop("_chaos_mode", None)

    with pytest.raises(ValidationError, match="_chaos_mode"):
        PropertyTransactionV1.model_validate(record)

    result = _check_jsonschema([_write_records([record], tmp_path, "missing-chaos")[0]])
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "_chaos_mode" in output, output


def test_schema_rejects_chaos_mode_without_chaos_origin(tmp_path: Path) -> None:
    record = dict(_fixture_records()[0])
    record["_data_origin"] = "synthetic_fixture"
    record["_chaos_mode"] = "duplicate"

    with pytest.raises(ValidationError, match="_chaos_mode"):
        PropertyTransactionV1.model_validate(record)

    result = _check_jsonschema([_write_records([record], tmp_path, "stray-chaos")[0]])
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "_chaos_mode" in output, output
