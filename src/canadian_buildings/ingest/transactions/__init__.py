"""Transactions consumer for the synthetic ``property_transactions`` stream."""

from __future__ import annotations

from .batches import BatchCounts, process_batch, split_batch, tombstone_dlq
from .cli import (
    DEFAULT_BATCH_SIZE,
    DEFAULT_IDLE_TIMEOUT_SECONDS,
    SUMMARY_SCHEMA_VERSION,
    TransactionRunSummary,
    build_parser,
    main,
)
from .errors import TransactionIngestError, TransactionInputError
from .schemas import (
    DLQ_ARROW_SCHEMA,
    DLQ_IDENTIFIER,
    DLQ_TABLE_NAME,
    NAMESPACE,
    PASS_ARROW_SCHEMA,
    PASS_IDENTIFIER,
    PASS_TABLE_NAME,
    TransactionTables,
    ensure_transaction_tables,
    reconcile_pii_properties,
)
from .sources import (
    ConsumerLike,
    InputMode,
    ParquetInput,
    build_consumer,
    open_parquet_input,
    read_backfill_batches,
    read_offline_lines,
    require_input_file,
    resolve_input_mode,
    stream_batches,
)
from .writer import append_dlq_rows, append_pass_rows

__all__ = [
    "DEFAULT_BATCH_SIZE",
    "DEFAULT_IDLE_TIMEOUT_SECONDS",
    "DLQ_ARROW_SCHEMA",
    "DLQ_IDENTIFIER",
    "DLQ_TABLE_NAME",
    "NAMESPACE",
    "PASS_ARROW_SCHEMA",
    "PASS_IDENTIFIER",
    "PASS_TABLE_NAME",
    "SUMMARY_SCHEMA_VERSION",
    "BatchCounts",
    "ConsumerLike",
    "InputMode",
    "ParquetInput",
    "TransactionIngestError",
    "TransactionInputError",
    "TransactionRunSummary",
    "TransactionTables",
    "append_dlq_rows",
    "append_pass_rows",
    "build_consumer",
    "build_parser",
    "ensure_transaction_tables",
    "main",
    "open_parquet_input",
    "process_batch",
    "read_backfill_batches",
    "read_offline_lines",
    "reconcile_pii_properties",
    "require_input_file",
    "resolve_input_mode",
    "split_batch",
    "stream_batches",
    "tombstone_dlq",
]
