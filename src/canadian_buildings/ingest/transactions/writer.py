"""Arrow conversion and Iceberg appends for the transactions consumer."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import pyarrow as pa
from pyiceberg.table import Table

from canadian_buildings.config.transactions import PropertyTransactionV1
from canadian_buildings.contracts.dlq import PropertyTransactionDlqV1

from .schemas import DLQ_ARROW_SCHEMA, PASS_ARROW_SCHEMA


def append_pass_rows(
    table: Table,
    rows: Sequence[PropertyTransactionV1],
    *,
    ingested_at: datetime,
) -> int:
    """Append validated records with the writer-added ``_ingested_at``.

    The payload's contract provenance (``_source_id``, ``_data_origin``,
    ``_batch_id``, ``_chaos_mode``) is preserved; only ``_ingested_at`` is
    added by the writer.
    """
    if not rows:
        return 0
    stamp = _utc(ingested_at)
    payload: list[dict[str, Any]] = []
    for row in rows:
        record = row.model_dump(by_alias=True, mode="python")
        record["_ingested_at"] = stamp
        payload.append(record)
    table.append(pa.Table.from_pylist(payload, schema=PASS_ARROW_SCHEMA))
    return len(rows)


def append_dlq_rows(table: Table, rows: Sequence[PropertyTransactionDlqV1]) -> int:
    """Append quarantine envelopes using each envelope's own ``_ingested_at``."""
    if not rows:
        return 0
    payload: list[dict[str, Any]] = []
    for row in rows:
        record = row.model_dump(by_alias=True, mode="python")
        record["_ingested_at"] = _utc(row.ingested_at)
        payload.append(record)
    table.append(pa.Table.from_pylist(payload, schema=DLQ_ARROW_SCHEMA))
    return len(rows)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("ingested_at must be timezone-aware")
    return value.astimezone(UTC)
