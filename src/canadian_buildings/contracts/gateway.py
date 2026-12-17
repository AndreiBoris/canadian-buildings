"""Reusable validation gateway for ``property_transactions`` v1 payloads."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from typing import Any, Final, cast

from pydantic import AwareDatetime, ValidationError

from canadian_buildings.config.models import NonEmptyString, StrictModel
from canadian_buildings.config.provenance import DataOrigin
from canadian_buildings.config.transactions import PropertyTransactionV1

from .dlq import (
    DlqErrorDetail,
    DlqErrorType,
    PropertyTransactionDlqV1,
    format_dlq_envelope,
)

RawEvent = str | bytes | Mapping[str, Any]

_DATA_ORIGINS: Final = frozenset({"real", "synthetic", "chaos"})
_SEMANTIC_ERROR_TYPES: Final = frozenset(
    {"greater_than", "greater_than_equal", "less_than", "less_than_equal", "value_error"}
)


class GatewayContext(StrictModel):
    """Ingestion metadata that the payload is not trusted to supply."""

    batch_id: NonEmptyString
    source_id: NonEmptyString
    data_origin: DataOrigin
    ingested_at: AwareDatetime


def validate_property_transaction(
    raw_payload: RawEvent,
    *,
    context: GatewayContext,
) -> PropertyTransactionV1 | PropertyTransactionDlqV1:
    """Validate one raw event into a typed record or a structured DLQ envelope.

    ``raw_payload`` may be a mapping (backfill/Parquet row) or JSON text/bytes
    (Redpanda message). Payload errors never raise: malformed JSON, non-object
    JSON, schema breaks, and semantic violations all return a
    ``PropertyTransactionDlqV1``. A non-JSON Python type is a programmer error
    and raises ``TypeError``.

    ``_ingested_at`` and ``_batch_id`` always come from ``context``. The DLQ
    envelope preserves a valid ``_data_origin`` and ``_source_id`` from the
    parsed payload, falling back to ``context`` when those values are absent,
    invalid, or unavailable because parsing failed. Pass records are returned
    exactly as validated; the Phase 2 writer adds ``_ingested_at`` to pass rows.
    """
    if isinstance(raw_payload, bytes):
        try:
            text = raw_payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            text = raw_payload.decode("utf-8", errors="backslashreplace")
            return _dlq(
                text,
                "malformed_json",
                [DlqErrorDetail(loc=[], msg=str(exc), type="json_invalid")],
                context,
                candidate=None,
            )
        candidate, parse_error = _parse_json(text)
    elif isinstance(raw_payload, str):
        text = raw_payload
        candidate, parse_error = _parse_json(text)
    else:
        text = _canonical_payload_text(raw_payload)
        candidate = raw_payload
        parse_error = None

    if parse_error is not None:
        error_type: DlqErrorType = (
            "malformed_json" if parse_error.type == "json_invalid" else "schema_validation"
        )
        return _dlq(text, error_type, [parse_error], context, candidate=None)

    try:
        return PropertyTransactionV1.model_validate(
            candidate,
            by_alias=True,
            by_name=False,
        )
    except ValidationError as exc:
        details = _error_details(exc)
        return _dlq(text, _classify(details), details, context, candidate=candidate)


def _canonical_payload_text(raw_payload: RawEvent) -> str:
    if isinstance(raw_payload, str):
        return raw_payload
    if isinstance(raw_payload, bytes):
        return raw_payload.decode("utf-8", errors="backslashreplace")
    if isinstance(raw_payload, Mapping):
        payload = dict(raw_payload)
        try:
            return json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
                allow_nan=False,
            )
        except ValueError:
            return json.dumps(
                _sanitize_non_finite(payload),
                sort_keys=True,
                separators=(",", ":"),
                default=str,
                allow_nan=False,
            )
    raise TypeError(f"unsupported payload type: {type(raw_payload).__name__}")


def _sanitize_non_finite(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, Mapping):
        return {key: _sanitize_non_finite(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_non_finite(item) for item in value]
    return value


def _reject_json_constant(value: str) -> None:
    raise json.JSONDecodeError(f"non-standard JSON constant: {value}", value, 0)


def _parse_json(text: str) -> tuple[Mapping[str, Any] | None, DlqErrorDetail | None]:
    try:
        parsed = json.loads(text, parse_constant=_reject_json_constant)
    except json.JSONDecodeError as exc:
        return None, DlqErrorDetail(loc=[], msg=exc.msg, type="json_invalid")
    if not isinstance(parsed, dict):
        return None, DlqErrorDetail(
            loc=[],
            msg="payload must be a JSON object",
            type="type_error",
        )
    return parsed, None


def _error_details(exc: ValidationError) -> list[DlqErrorDetail]:
    details = [
        DlqErrorDetail(
            loc=[str(part) for part in error["loc"]],
            msg=error["msg"],
            type=error["type"],
        )
        for error in exc.errors(include_url=False, include_context=False, include_input=False)
    ]
    return sorted(details, key=lambda detail: (tuple(detail.loc), detail.type, detail.msg))


def _classify(details: Sequence[DlqErrorDetail]) -> DlqErrorType:
    if details and all(detail.type in _SEMANTIC_ERROR_TYPES for detail in details):
        return "semantic_validation"
    return "schema_validation"


def _payload_provenance(
    candidate: Mapping[str, Any] | None,
    context: GatewayContext,
) -> tuple[DataOrigin, str]:
    data_origin: DataOrigin = context.data_origin
    source_id: str = context.source_id
    if candidate is not None:
        raw_origin = candidate.get("_data_origin")
        if isinstance(raw_origin, str) and raw_origin in _DATA_ORIGINS:
            data_origin = cast(DataOrigin, raw_origin)
        raw_source_id = candidate.get("_source_id")
        if isinstance(raw_source_id, str) and raw_source_id.strip():
            source_id = raw_source_id.strip()
    return data_origin, source_id


def _dlq(
    text: str,
    error_type: DlqErrorType,
    details: list[DlqErrorDetail],
    context: GatewayContext,
    *,
    candidate: Mapping[str, Any] | None,
) -> PropertyTransactionDlqV1:
    data_origin, source_id = _payload_provenance(candidate, context)
    return format_dlq_envelope(
        raw_payload=text,
        error_type=error_type,
        error_details=details,
        batch_id=context.batch_id,
        source_id=source_id,
        data_origin=data_origin,
        ingested_at=context.ingested_at,
    )
