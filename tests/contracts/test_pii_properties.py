"""Offline tests for deterministic PII-to-Iceberg property extraction."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from canadian_buildings.contracts import (
    extract_pii_paths,
    pii_table_properties,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = REPO_ROOT / "contracts" / "property_transactions.schema.json"

EXPECTED_PATHS = (
    "grantees.email",
    "grantees.name",
    "grantors.name",
    "owner_id",
)


def _committed_schema() -> dict[str, Any]:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert isinstance(schema, dict)
    return schema


def test_extract_pii_paths_from_model_is_deterministic() -> None:
    assert extract_pii_paths() == EXPECTED_PATHS
    assert extract_pii_paths() == extract_pii_paths()


def test_extract_pii_paths_from_committed_schema_matches_model() -> None:
    assert extract_pii_paths(_committed_schema()) == EXPECTED_PATHS


def test_pii_table_properties_are_canonical_iceberg_keys() -> None:
    assert pii_table_properties() == {
        "pii.grantees.email": "true",
        "pii.grantees.name": "true",
        "pii.grantors.name": "true",
        "pii.owner_id": "true",
    }


def test_false_x_pii_annotation_fails_closed() -> None:
    schema = copy.deepcopy(_committed_schema())
    schema["properties"]["owner_id"]["x-pii"] = False
    with pytest.raises(ValueError, match="x-pii"):
        extract_pii_paths(schema)


def test_x_pii_sibling_next_to_ref_is_read() -> None:
    schema = {
        "$defs": {
            "Party": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
            }
        },
        "type": "object",
        "properties": {
            "grantee": {
                "$ref": "#/$defs/Party",
                "x-pii": True,
            }
        },
    }
    assert extract_pii_paths(schema) == ("grantee",)


@pytest.mark.parametrize(
    ("schema", "match"),
    [
        (
            {
                "type": "object",
                "properties": {"x": {"$ref": "https://example.com/schema"}},
            },
            "unsupported",
        ),
        (
            {
                "$defs": {},
                "type": "object",
                "properties": {"x": {"$ref": "#/$defs/Missing"}},
            },
            "unresolved",
        ),
        (
            {
                "$defs": {"Node": {"$ref": "#/$defs/Node"}},
                "type": "object",
                "properties": {"node": {"$ref": "#/$defs/Node"}},
            },
            "recursive",
        ),
        ({"type": "object", "x-pii": True}, "root"),
    ],
    ids=["external-ref", "unresolved-ref", "recursive-ref", "root-pii"],
)
def test_pii_fail_closed_guards(schema: dict[str, Any], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        extract_pii_paths(schema)
