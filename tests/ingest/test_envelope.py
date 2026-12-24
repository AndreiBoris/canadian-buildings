"""Source ingest provenance envelope contract."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any, cast

import pytest

from canadian_buildings.config import DataOrigin
from canadian_buildings.ingest.envelope import (
    ENVELOPE_FIELDS,
    EnvelopeContext,
    SourceDataOrigin,
    apply_envelope,
)
from canadian_buildings.ingest.errors import EnvelopeCollisionError, IngestConfigError

FIXED_TIME = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


def _context(**overrides: Any) -> EnvelopeContext:
    values: dict[str, Any] = {
        "ingested_at": FIXED_TIME,
        "source_url": "https://example.invalid/permits.csv",
        "source_id": "toronto_building_permits",
        "batch_id": "batch-test",
        "city": "toronto",
        "data_origin": "synthetic",
    }
    values.update(overrides)
    return EnvelopeContext(**values)


def test_envelope_is_injected_without_touching_upstream_columns() -> None:
    row = {
        "PERMIT_NUM": "26 000001 BLD",
        "source_id": "upstream-odoo-1",
        "_id": "1",
        "nested": {"k": "v"},
    }
    original = dict(row)

    enriched = list(apply_envelope([row], _context()))

    assert row == original, "upstream mapping must not be mutated"
    assert enriched == [
        {
            **original,
            "_ingested_at": FIXED_TIME,
            "_source_url": "https://example.invalid/permits.csv",
            "_source_id": "toronto_building_permits",
            "_batch_id": "batch-test",
            "_city": "toronto",
            "_data_origin": "synthetic",
        }
    ]
    assert enriched[0]["source_id"] == "upstream-odoo-1"
    assert enriched[0]["_source_id"] != enriched[0]["source_id"]
    assert enriched[0]["_id"] == "1"


def test_envelope_fields_are_exactly_the_ticket_set() -> None:
    assert {
        "_ingested_at",
        "_source_url",
        "_source_id",
        "_batch_id",
        "_city",
        "_data_origin",
    } == ENVELOPE_FIELDS


def test_city_is_none_for_federal_sources() -> None:
    enriched = list(apply_envelope([{"id": "abc"}], _context(city=None)))

    assert enriched[0]["_city"] is None


def test_ingested_at_is_normalized_to_utc() -> None:
    offset = timezone(timedelta(hours=-5))
    local = datetime(2026, 1, 15, 7, 0, tzinfo=offset)

    enriched = list(apply_envelope([{"a": "b"}], _context(ingested_at=local)))

    assert enriched[0]["_ingested_at"] == FIXED_TIME
    assert enriched[0]["_ingested_at"].tzinfo == UTC


def test_origin_is_a_subset_of_data_origin_and_rejects_chaos() -> None:
    from typing import get_args

    assert set(get_args(SourceDataOrigin.__value__)) == {"real", "synthetic"}
    assert set(get_args(SourceDataOrigin.__value__)) <= set(get_args(DataOrigin))

    with pytest.raises(IngestConfigError, match="_data_origin"):
        _context(data_origin=cast(Any, "chaos"))


def test_naive_ingested_at_is_rejected() -> None:
    with pytest.raises(IngestConfigError, match="timezone-aware"):
        _context(ingested_at=datetime(2026, 1, 15, 12, 0))


@pytest.mark.parametrize("field_name", ["source_url", "source_id", "batch_id"])
def test_empty_provenance_fields_are_rejected(field_name: str) -> None:
    with pytest.raises(IngestConfigError, match=field_name):
        _context(**{field_name: "   "})


def test_reserved_column_collision_raises_on_the_offending_row() -> None:
    rows = [{"PERMIT_NUM": "1"}, {"PERMIT_NUM": "2", "_source_id": "upstream"}]

    iterator = apply_envelope(rows, _context())
    assert next(iterator)["PERMIT_NUM"] == "1"
    with pytest.raises(EnvelopeCollisionError, match="_source_id"):
        next(iterator)


def test_no_chaos_mode_column_is_ever_added() -> None:
    enriched = list(apply_envelope([{"a": "b"}], _context()))

    assert "_chaos_mode" not in enriched[0]
    assert enriched[0]["_data_origin"] in {"real", "synthetic"}
