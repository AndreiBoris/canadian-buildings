"""Offline tests for the shared property_transactions validation gateway."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from pydantic import ValidationError

from canadian_buildings.config import PropertyTransactionV1
from canadian_buildings.contracts import (
    GatewayContext,
    PropertyTransactionDlqV1,
    format_dlq_envelope,
    validate_property_transaction,
)

FIXED_INGESTED_AT = datetime(2026, 1, 1, tzinfo=UTC)


def _context() -> GatewayContext:
    return GatewayContext(
        batch_id="batch-context",
        source_id="producer_stream",
        data_origin="synthetic",
        ingested_at=FIXED_INGESTED_AT,
    )


def _event() -> dict[str, Any]:
    return {
        "transaction_id": "tx-test-0001",
        "odb_id": "00000000000000000000000000000001",
        "owner_id": "owner-test-0001",
        "status": "CONDITIONAL",
        "sale_price_cad": 500000,
        "event_ts": "2026-01-01T00:00:00Z",
        "grantors": [{"name": "Example Holdings Inc.", "ownership_pct": 100.0}],
        "grantees": [
            {
                "name": "Alex Example",
                "ownership_pct": 100.0,
                "email": "alex.example@example.invalid",
            }
        ],
        "encumbrances": [],
        "deed_covenants_or_notes": None,
        "_data_origin": "synthetic",
        "_source_id": "producer_stream",
        "_batch_id": "batch-test",
    }


def _validate(event: dict[str, Any]) -> PropertyTransactionV1 | PropertyTransactionDlqV1:
    return validate_property_transaction(event, context=_context())


def _reject_constant(value: str) -> None:
    raise ValueError(value)


def test_valid_mapping_passes_as_typed_record() -> None:
    result = _validate(_event())
    assert isinstance(result, PropertyTransactionV1)
    assert result.owner_id == "owner-test-0001"
    assert result.grantees[0].email == "alex.example@example.invalid"


def test_valid_json_bytes_passes_as_typed_record() -> None:
    result = validate_property_transaction(
        json.dumps(_event()).encode("utf-8"),
        context=_context(),
    )
    assert isinstance(result, PropertyTransactionV1)
    assert result.transaction_id == "tx-test-0001"


def test_malformed_json_returns_dlq_envelope() -> None:
    raw = '{"transaction_id": '
    result = validate_property_transaction(raw, context=_context())
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "malformed_json"
    assert result.raw_payload == raw
    assert result.error_details[0].type == "json_invalid"
    assert result.data_origin == "synthetic"
    assert result.source_id == "producer_stream"


def test_empty_payload_returns_malformed_json_dlq() -> None:
    result = validate_property_transaction("", context=_context())
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "malformed_json"
    assert result.raw_payload == ""


def test_invalid_utf8_bytes_returns_malformed_json_dlq() -> None:
    result = validate_property_transaction(b"\xff\xfe", context=_context())
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "malformed_json"
    assert result.error_details[0].type == "json_invalid"


def test_nan_json_text_returns_malformed_json_dlq() -> None:
    result = validate_property_transaction(
        '{"transaction_id": "tx-test-0001", "sale_price_cad": NaN}',
        context=_context(),
    )
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "malformed_json"
    assert result.error_details[0].type == "json_invalid"


def test_non_object_json_returns_schema_dlq() -> None:
    result = validate_property_transaction("[]", context=_context())
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "schema_validation"
    assert result.error_details[0].type == "type_error"


def test_wrong_field_type_returns_schema_dlq() -> None:
    event = _event()
    event["sale_price_cad"] = "INVALID_TYPE"
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "schema_validation"
    assert result.error_details[0].loc == ["sale_price_cad"]


def test_numeric_string_returns_schema_dlq() -> None:
    event = _event()
    event["sale_price_cad"] = "100"
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "schema_validation"
    assert result.error_details[0].type == "number_type"


def test_numeric_event_ts_string_returns_schema_dlq() -> None:
    event = _event()
    event["event_ts"] = "1700000000"
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "schema_validation"
    assert result.error_details[0].type == "datetime_type"


def test_mapping_with_datetime_event_ts_passes() -> None:
    event = _event()
    event["event_ts"] = datetime(2026, 1, 1, tzinfo=UTC)
    result = _validate(event)
    assert isinstance(result, PropertyTransactionV1)
    assert result.event_ts == datetime(2026, 1, 1, tzinfo=UTC)


def test_missing_required_field_returns_schema_dlq() -> None:
    event = _event()
    del event["owner_id"]
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "schema_validation"
    assert result.error_details[0].loc == ["owner_id"]


def test_unknown_field_returns_schema_dlq() -> None:
    event = _event()
    event["unexpected"] = True
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "schema_validation"
    assert result.error_details[0].loc == ["unexpected"]


def test_unaliased_provenance_keys_return_schema_dlq() -> None:
    event = _event()
    event["data_origin"] = event.pop("_data_origin")
    event["source_id"] = event.pop("_source_id")
    event["batch_id"] = event.pop("_batch_id")
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "schema_validation"


def test_mixed_schema_and_semantic_errors_use_schema_precedence() -> None:
    event = _event()
    event["sale_price_cad"] = "INVALID_TYPE"
    event["grantors"][0]["ownership_pct"] = 0.0
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "schema_validation"


@pytest.mark.parametrize("event_ts", [" 1700000000 ", "1.7e9"])
def test_whitespace_numeric_event_ts_in_json_bytes_returns_schema_dlq(
    event_ts: str,
) -> None:
    event = _event()
    event["event_ts"] = event_ts
    result = validate_property_transaction(
        json.dumps(event).encode("utf-8"),
        context=_context(),
    )
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "schema_validation"
    assert result.error_details[0].type == "datetime_type"


def test_mapping_with_nan_serializes_strict_json_raw_payload() -> None:
    event = _event()
    event["sale_price_cad"] = float("nan")
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)
    parsed = json.loads(result.raw_payload, parse_constant=_reject_constant)
    assert parsed["sale_price_cad"] == "nan"


def test_negative_sale_price_returns_semantic_dlq() -> None:
    event = _event()
    event["sale_price_cad"] = -1
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "semantic_validation"
    assert result.error_details[0].type == "greater_than_equal"


def test_zero_ownership_pct_returns_semantic_dlq() -> None:
    event = _event()
    event["grantors"][0]["ownership_pct"] = 0.0
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "semantic_validation"
    assert result.error_details[0].type == "greater_than"


def test_grantee_ownership_sum_must_be_100() -> None:
    event = _event()
    event["grantees"] = [
        {"name": "Alex Example", "ownership_pct": 60.0, "email": "alex@example.invalid"},
        {"name": "Jordan Sample", "ownership_pct": 30.0, "email": "jordan@example.invalid"},
    ]
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "semantic_validation"
    assert result.error_details[0].loc == []
    assert result.error_details[0].type == "value_error"


def test_valid_grantee_split_passes() -> None:
    event = _event()
    event["grantees"] = [
        {"name": "Alex Example", "ownership_pct": 60.0, "email": "alex@example.invalid"},
        {"name": "Jordan Sample", "ownership_pct": 40.0, "email": "jordan@example.invalid"},
    ]
    result = _validate(event)
    assert isinstance(result, PropertyTransactionV1)


def test_malformed_grantee_email_returns_schema_dlq() -> None:
    event = _event()
    event["grantees"][0]["email"] = "not-an-email"
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "schema_validation"
    assert result.error_details[0].loc == ["grantees", "0", "email"]
    assert result.error_details[0].type == "string_pattern_mismatch"


def test_stray_grantor_email_returns_schema_dlq() -> None:
    event = _event()
    event["grantors"][0]["email"] = "alex.example@example.invalid"
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "schema_validation"
    assert result.error_details[0].loc == ["grantors", "0", "email"]
    assert result.error_details[0].type == "extra_forbidden"


def test_chaos_without_mode_preserves_payload_provenance() -> None:
    event = _event()
    event["_data_origin"] = "chaos"
    event["_source_id"] = "chaos_injector"
    event.pop("_chaos_mode", None)
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "semantic_validation"
    assert result.data_origin == "chaos"
    assert result.source_id == "chaos_injector"


def test_dlq_falls_back_to_context_for_invalid_provenance() -> None:
    event = _event()
    event["_data_origin"] = "legacy_origin"
    event["_source_id"] = ""
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.data_origin == "synthetic"
    assert result.source_id == "producer_stream"


def test_whitespace_only_source_id_falls_back_to_context() -> None:
    event = _event()
    event["_source_id"] = "   "
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.source_id == "producer_stream"


def test_whitespace_only_owner_id_returns_schema_dlq() -> None:
    event = _event()
    event["owner_id"] = "   "
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)
    assert result.error_type == "schema_validation"


def test_dlq_envelope_has_exact_fields_and_context() -> None:
    event = _event()
    event["sale_price_cad"] = -1
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)

    payload = result.model_dump(by_alias=True, mode="json")
    assert set(payload) == {
        "raw_payload",
        "error_type",
        "error_details",
        "contract_version",
        "_ingested_at",
        "_batch_id",
        "_data_origin",
        "_source_id",
    }
    assert payload["contract_version"] == "property_transactions.v1"
    assert payload["_ingested_at"] == "2026-01-01T00:00:00Z"
    assert payload["_batch_id"] == "batch-context"
    assert payload["_data_origin"] == "synthetic"
    assert payload["_source_id"] == "producer_stream"


def test_dlq_error_details_exclude_input_and_context() -> None:
    event = _event()
    event["sale_price_cad"] = "INVALID_TYPE"
    result = _validate(event)
    assert isinstance(result, PropertyTransactionDlqV1)
    assert set(result.error_details[0].model_dump()) == {"loc", "msg", "type"}


def test_dlq_envelope_requires_at_least_one_error_detail() -> None:
    with pytest.raises(ValidationError):
        format_dlq_envelope(
            raw_payload="{}",
            error_type="schema_validation",
            error_details=[],
            batch_id="batch-context",
            source_id="producer_stream",
            data_origin="synthetic",
            ingested_at=FIXED_INGESTED_AT,
        )


@pytest.mark.parametrize(
    "context",
    [
        {
            "batch_id": "",
            "source_id": "producer_stream",
            "data_origin": "synthetic",
            "ingested_at": FIXED_INGESTED_AT,
        },
        {
            "batch_id": "batch-context",
            "source_id": "producer_stream",
            "data_origin": "synthetic",
            "ingested_at": datetime(2026, 1, 1),
        },
    ],
    ids=["empty-batch-id", "naive-ingested-at"],
)
def test_invalid_context_fails_closed(context: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        GatewayContext(**context)


def test_unsupported_payload_type_raises_type_error() -> None:
    with pytest.raises(TypeError, match="unsupported payload type"):
        validate_property_transaction(cast(Any, 123), context=_context())


def test_valid_event_is_not_mutated() -> None:
    event = _event()
    snapshot = copy.deepcopy(event)
    _validate(event)
    assert event == snapshot
