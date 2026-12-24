"""Gateway routing and pass/DLQ commits for one transaction-stream micro-batch."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from canadian_buildings.config.transactions import PropertyTransactionV1
from canadian_buildings.contracts.dlq import (
    DlqErrorDetail,
    PropertyTransactionDlqV1,
    format_dlq_envelope,
)
from canadian_buildings.contracts.gateway import (
    GatewayContext,
    RawEvent,
    validate_property_transaction,
)
from canadian_buildings.lakehouse.settings import LakehouseSettings

from .errors import TransactionIngestError, collect_pii_values, sanitized_error
from .schemas import TransactionTables
from .writer import append_dlq_rows, append_pass_rows


@dataclass(frozen=True)
class BatchCounts:
    """Observed counts for one successfully committed micro-batch."""

    received: int
    committed: int
    quarantined: int


def tombstone_dlq(context: GatewayContext) -> PropertyTransactionDlqV1:
    """Convert a Kafka ``None`` value into a ``malformed_json`` DLQ envelope.

    The gateway accepts JSON text/bytes or mappings, not ``None``, so a
    tombstone is the one envelope built directly. ``raw_payload="null"`` is the
    faithful Kafka value and keeps the row auditable without logging it.
    """
    return format_dlq_envelope(
        raw_payload="null",
        error_type="malformed_json",
        error_details=[
            DlqErrorDetail(
                loc=[],
                msg="Kafka message value is null (tombstone)",
                type="json_invalid",
            )
        ],
        batch_id=context.batch_id,
        source_id=context.source_id,
        data_origin=context.data_origin,
        ingested_at=context.ingested_at,
    )


def split_batch(
    raw_events: Sequence[RawEvent | None],
    *,
    context: GatewayContext,
) -> tuple[list[PropertyTransactionV1], list[PropertyTransactionDlqV1]]:
    """Route every event through the ``#101`` gateway in input order."""
    pass_rows: list[PropertyTransactionV1] = []
    dlq_rows: list[PropertyTransactionDlqV1] = []
    for event in raw_events:
        if event is None:
            dlq_rows.append(tombstone_dlq(context))
            continue
        result = validate_property_transaction(event, context=context)
        if isinstance(result, PropertyTransactionV1):
            pass_rows.append(result)
        else:
            dlq_rows.append(result)
    return pass_rows, dlq_rows


def process_batch(
    raw_events: Sequence[RawEvent | None],
    *,
    tables: TransactionTables,
    context: GatewayContext,
    settings: LakehouseSettings,
) -> BatchCounts:
    """Commit the valid rows and quarantine the invalid rows for one batch.

    Pass rows are appended first, then DLQ rows. Any append failure is
    sanitized with the batch's PII values and raised outside the ``except``
    block so the caller can withhold the Kafka offset commit.
    """
    pass_rows, dlq_rows = split_batch(raw_events, context=context)
    pii_values = collect_pii_values(raw_events, pass_rows, dlq_rows)
    committed = 0
    quarantined = 0
    failure: TransactionIngestError | None = None
    try:
        committed = append_pass_rows(
            tables.pass_table,
            pass_rows,
            ingested_at=context.ingested_at,
        )
        quarantined = append_dlq_rows(tables.dlq_table, dlq_rows)
    except Exception as exc:
        failure = sanitized_error(
            "failed to commit transaction batch",
            exc,
            settings,
            pii_values=pii_values,
        )
        del exc
    if failure is not None:
        raise failure from None
    return BatchCounts(
        received=len(raw_events),
        committed=committed,
        quarantined=quarantined,
    )
