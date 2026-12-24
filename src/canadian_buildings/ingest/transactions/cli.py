"""Transactions consumer CLI for the ``property_transactions`` stream.

Inputs:
- ``--mode stream``: Redpanda ``property_transactions`` topic.
- ``--mode backfill --input <parquet>``: Zstd Parquet seed file.
- ``--offline`` or ``USE_FIXTURES=true``: committed JSONL fixture.

Writes:
- ``ingest_transactions.property_transactions`` with contract-derived
  ``pii.<column> = "true"`` Iceberg table properties.
- ``ingest_transactions.dlq_property_transactions`` for malformed, schema, and
  semantic failures; no ``pii.*`` tags are added to the DLQ.

Exit codes: ``0`` success, ``1`` runtime failure, ``2`` usage/config/input
error. The JSON summary (``schema_version: 1``) is the only stdout output;
diagnostics go to stderr and are sanitized of scoped keys and batch PII.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final, Literal, cast

from pyiceberg.catalog import Catalog

from canadian_buildings.config import PROPERTY_TRANSACTIONS_SOURCE_ID, fixture_path
from canadian_buildings.contracts.gateway import GatewayContext, RawEvent
from canadian_buildings.env_file import resolve_environ
from canadian_buildings.ingest.runner import new_batch_id, utcnow
from canadian_buildings.lakehouse.clients import get_iceberg_catalog
from canadian_buildings.lakehouse.settings import LakehouseSettings
from canadian_buildings.streaming.settings import StreamingSettings

from .batches import BatchCounts, process_batch
from .errors import TransactionIngestError, TransactionInputError, sanitized_error
from .schemas import NAMESPACE, TransactionTables, ensure_transaction_tables
from .sources import (
    ConsumerLike,
    InputMode,
    ParquetInput,
    open_parquet_input,
    read_backfill_batches,
    read_offline_lines,
    require_input_file,
    resolve_input_mode,
    stream_batches,
)

SUMMARY_SCHEMA_VERSION: Final = 1
DEFAULT_BATCH_SIZE: Final = 500
DEFAULT_IDLE_TIMEOUT_SECONDS: Final = 5.0

STREAM_SOURCE_ID: Final = "producer_stream"
BACKFILL_SOURCE_ID: Final = "producer_backfill"
OFFLINE_SOURCE_ID: Final = "synthetic_fixture"
FALLBACK_DATA_ORIGIN: Final = "synthetic"


@dataclass(frozen=True)
class TransactionRunSummary:
    """Structured, machine-readable outcome of one transactions-consumer CLI run."""

    schema_version: int
    mode: InputMode
    namespace: str
    batch_id: str
    received: int
    committed: int
    quarantined: int
    offsets_committed: bool
    status: Literal["succeeded", "failed"]
    error: str | None

    def to_json(self) -> str:
        """Serialize the summary as one stable JSON object."""
        return json.dumps(
            {
                "schema_version": self.schema_version,
                "mode": self.mode,
                "namespace": self.namespace,
                "batch_id": self.batch_id,
                "received": self.received,
                "committed": self.committed,
                "quarantined": self.quarantined,
                "offsets_committed": self.offsets_committed,
                "status": self.status,
                "error": self.error,
            },
            sort_keys=True,
        )


class TransactionRunFailure(TransactionIngestError):
    """A runtime failure carrying the counts observed before the failure."""

    def __init__(self, message: str, summary: TransactionRunSummary) -> None:
        super().__init__(message)
        self.summary = summary


def build_parser() -> argparse.ArgumentParser:
    """Return the argument parser for ``python -m canadian_buildings.ingest.transactions``."""
    parser = argparse.ArgumentParser(
        prog="canadian-buildings-transactions",
        description=(
            "Consume synthetic property_transactions into "
            "ingest_transactions.property_transactions and the Iceberg DLQ."
        ),
        epilog=(
            "Exit codes: 0 success, 1 runtime failure, 2 usage/config/input error. "
            "Stream mode is a bounded run: it stops after --max-messages or when "
            "--idle-timeout expires with no messages."
        ),
    )
    parser.add_argument(
        "--mode",
        choices=("stream", "backfill"),
        default=None,
        help="input mode; omit with --offline or USE_FIXTURES=true",
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=None,
        metavar="PARQUET_PATH",
        help="Zstd Parquet seed file; required with --mode backfill",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="force fixture mode even when USE_FIXTURES=false",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        metavar="N",
        help=f"maximum rows per micro-batch (default: {DEFAULT_BATCH_SIZE})",
    )
    parser.add_argument(
        "--max-messages",
        type=int,
        default=None,
        metavar="N",
        help="stop after N raw messages (default: run until idle)",
    )
    parser.add_argument(
        "--idle-timeout",
        type=float,
        default=DEFAULT_IDLE_TIMEOUT_SECONDS,
        metavar="SECONDS",
        help=(
            "stream-only idle timeout before ending the run "
            f"(default: {DEFAULT_IDLE_TIMEOUT_SECONDS})"
        ),
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    settings: LakehouseSettings | None = None,
    streaming_settings: StreamingSettings | None = None,
    catalog_factory: Callable[[LakehouseSettings], Catalog] = get_iceberg_catalog,
    consumer_factory: Callable[[StreamingSettings], ConsumerLike] | None = None,
    now: Callable[[], datetime] = utcnow,
    batch_id_factory: Callable[[str], str] = new_batch_id,
    fixtures_root: str | Path | None = None,
) -> int:
    """Run the transactions consumer and return a process exit code.

    Every collaborator is injectable so offline tests can exercise the real CLI
    path with a fake catalog and broker. Configuration, settings, and input
    validation happen before the catalog is touched; tables are prepared before
    a stream consumer is constructed or subscribed.
    """
    args = build_parser().parse_args(argv)
    try:
        env = resolve_environ(environ)
        mode = resolve_input_mode(mode=args.mode, offline=args.offline, environ=env)
        _validate_options(args)
        resolved_settings = (
            settings if settings is not None else LakehouseSettings.from_env(environ=environ)
        )
        resolved_streaming = _resolve_streaming_settings(
            mode,
            streaming_settings=streaming_settings,
            environ=environ,
        )
        parquet_input, offline_lines = _prepare_input(
            mode,
            args=args,
            fixtures_root=fixtures_root,
        )
        batch_id = batch_id_factory(_source_id_for_mode(mode))
    except (TransactionInputError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        catalog = catalog_factory(resolved_settings)
    except Exception as exc:
        failure = sanitized_error("failed to open the Iceberg catalog", exc, resolved_settings)
        del exc
        return _exit_failure(mode, batch_id, failure)

    try:
        try:
            tables = ensure_transaction_tables(catalog, settings=resolved_settings)
        except TransactionIngestError as exc:
            return _exit_failure(mode, batch_id, exc)
        except Exception as exc:
            failure = sanitized_error(
                "failed to prepare ingest_transactions tables",
                exc,
                resolved_settings,
            )
            del exc
            return _exit_failure(mode, batch_id, failure)

        try:
            if mode == "stream":
                if resolved_streaming is None:
                    raise ValueError("streaming settings were not resolved")
                summary = _run_stream(
                    consumer_factory=consumer_factory,
                    streaming_settings=resolved_streaming,
                    tables=tables,
                    settings=resolved_settings,
                    batch_id=batch_id,
                    batch_size=args.batch_size,
                    max_messages=args.max_messages,
                    idle_timeout=args.idle_timeout,
                    now=now,
                )
            else:
                summary = _run_bounded(
                    mode=mode,
                    tables=tables,
                    settings=resolved_settings,
                    batch_id=batch_id,
                    parquet_input=parquet_input,
                    offline_lines=offline_lines,
                    batch_size=args.batch_size,
                    max_messages=args.max_messages,
                    now=now,
                )
        except TransactionRunFailure as exc:
            print(f"error: {exc}", file=sys.stderr)
            print(exc.summary.to_json())
            return 1
        except TransactionInputError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except TransactionIngestError as exc:
            return _exit_failure(mode, batch_id, exc)
        except Exception as exc:
            failure = sanitized_error("transaction consumption failed", exc, resolved_settings)
            del exc
            return _exit_failure(mode, batch_id, failure)

        print(summary.to_json())
        return 0 if summary.status == "succeeded" else 1
    finally:
        with contextlib.suppress(Exception):
            catalog.close()


def _validate_options(args: argparse.Namespace) -> None:
    if args.batch_size < 1:
        raise ValueError("--batch-size must be a positive integer")
    if args.max_messages is not None and args.max_messages < 1:
        raise ValueError("--max-messages must be a positive integer")
    if not math.isfinite(args.idle_timeout) or args.idle_timeout <= 0:
        raise ValueError("--idle-timeout must be a finite number greater than 0")


def _resolve_streaming_settings(
    mode: InputMode,
    *,
    streaming_settings: StreamingSettings | None,
    environ: Mapping[str, str] | None,
) -> StreamingSettings | None:
    if mode != "stream":
        return None
    return (
        streaming_settings
        if streaming_settings is not None
        else StreamingSettings.from_env(environ=environ)
    )


def _prepare_input(
    mode: InputMode,
    *,
    args: argparse.Namespace,
    fixtures_root: str | Path | None,
) -> tuple[ParquetInput | None, list[str] | None]:
    if mode == "backfill":
        if args.input is None:
            raise ValueError("--input is required with --mode backfill")
        return open_parquet_input(require_input_file(cast(Path, args.input))), None
    if args.input is not None:
        raise ValueError("--input is only valid with --mode backfill")
    if mode == "offline":
        path = fixture_path(PROPERTY_TRANSACTIONS_SOURCE_ID, fixtures_root=fixtures_root)
        return None, read_offline_lines(require_input_file(path))
    return None, None


def _source_id_for_mode(mode: InputMode) -> str:
    if mode == "stream":
        return STREAM_SOURCE_ID
    if mode == "backfill":
        return BACKFILL_SOURCE_ID
    return OFFLINE_SOURCE_ID


def _context(mode: InputMode, *, batch_id: str, ingested_at: datetime) -> GatewayContext:
    return GatewayContext(
        batch_id=batch_id,
        source_id=_source_id_for_mode(mode),
        data_origin=FALLBACK_DATA_ORIGIN,
        ingested_at=ingested_at,
    )


def _run_stream(
    *,
    consumer_factory: Callable[[StreamingSettings], ConsumerLike] | None,
    streaming_settings: StreamingSettings,
    tables: TransactionTables,
    settings: LakehouseSettings,
    batch_id: str,
    batch_size: int,
    max_messages: int | None,
    idle_timeout: float,
    now: Callable[[], datetime],
) -> TransactionRunSummary:
    from .sources import build_consumer

    factory = build_consumer if consumer_factory is None else consumer_factory
    received = 0
    committed = 0
    quarantined = 0
    offsets_committed = False
    consumer: ConsumerLike | None = None
    failure: TransactionIngestError | None = None
    try:
        consumer = cast(ConsumerLike, factory(streaming_settings))
        consumer.subscribe([streaming_settings.property_transactions_topic])
        for messages in stream_batches(
            consumer,
            batch_size=batch_size,
            max_messages=max_messages,
            idle_timeout=idle_timeout,
        ):
            context = _context("stream", batch_id=batch_id, ingested_at=now())
            counts = process_batch(
                [message.value() for message in messages],
                tables=tables,
                context=context,
                settings=settings,
            )
            consumer.commit(asynchronous=False)
            received += counts.received
            committed += counts.committed
            quarantined += counts.quarantined
            offsets_committed = True
    except Exception as exc:
        failure = sanitized_error("stream consumption failed", exc, settings)
        del exc
    finally:
        if consumer is not None:
            with contextlib.suppress(Exception):
                consumer.close()

    if failure is not None:
        summary = _summary(
            mode="stream",
            batch_id=batch_id,
            received=received,
            committed=committed,
            quarantined=quarantined,
            offsets_committed=offsets_committed,
            status="failed",
            error=str(failure),
        )
        raise TransactionRunFailure(str(failure), summary) from None
    return _summary(
        mode="stream",
        batch_id=batch_id,
        received=received,
        committed=committed,
        quarantined=quarantined,
        offsets_committed=offsets_committed,
        status="succeeded",
    )


def _run_bounded(
    *,
    mode: Literal["backfill", "offline"],
    tables: TransactionTables,
    settings: LakehouseSettings,
    batch_id: str,
    parquet_input: ParquetInput | None,
    offline_lines: list[str] | None,
    batch_size: int,
    max_messages: int | None,
    now: Callable[[], datetime],
) -> TransactionRunSummary:
    if mode == "backfill":
        if parquet_input is None:
            raise TransactionInputError("Parquet input was not prepared")
        batches: Iterator[Sequence[RawEvent | None]] = cast(
            Iterator[Sequence[RawEvent | None]],
            read_backfill_batches(parquet_input, batch_size=batch_size),
        )
    else:
        if offline_lines is None:
            raise TransactionInputError("offline fixture was not prepared")
        batches = _chunk(offline_lines, batch_size)

    received = 0
    committed = 0
    quarantined = 0
    failure: TransactionIngestError | None = None
    try:
        for rows in batches:
            if max_messages is not None:
                remaining = max_messages - received
                if remaining <= 0:
                    break
                rows = rows[:remaining]
            if not rows:
                continue
            context = _context(mode, batch_id=batch_id, ingested_at=now())
            counts: BatchCounts = process_batch(
                cast(Sequence[RawEvent | None], rows),
                tables=tables,
                context=context,
                settings=settings,
            )
            received += counts.received
            committed += counts.committed
            quarantined += counts.quarantined
            if max_messages is not None and received >= max_messages:
                break
    except TransactionInputError:
        raise
    except Exception as exc:
        failure = sanitized_error("transaction input processing failed", exc, settings)
        del exc

    if failure is not None:
        summary = _summary(
            mode=mode,
            batch_id=batch_id,
            received=received,
            committed=committed,
            quarantined=quarantined,
            status="failed",
            error=str(failure),
        )
        raise TransactionRunFailure(str(failure), summary) from None
    return _summary(
        mode=mode,
        batch_id=batch_id,
        received=received,
        committed=committed,
        quarantined=quarantined,
        status="succeeded",
    )


def _chunk(values: Sequence[str], size: int) -> Iterator[list[str]]:
    for index in range(0, len(values), size):
        yield list(values[index : index + size])


def _summary(
    *,
    mode: InputMode,
    batch_id: str,
    received: int = 0,
    committed: int = 0,
    quarantined: int = 0,
    offsets_committed: bool = False,
    status: Literal["succeeded", "failed"],
    error: str | None = None,
) -> TransactionRunSummary:
    return TransactionRunSummary(
        schema_version=SUMMARY_SCHEMA_VERSION,
        mode=mode,
        namespace=NAMESPACE,
        batch_id=batch_id,
        received=received,
        committed=committed,
        quarantined=quarantined,
        offsets_committed=offsets_committed,
        status=status,
        error=error,
    )


def _exit_failure(mode: InputMode, batch_id: str, failure: TransactionIngestError) -> int:
    print(f"error: {failure}", file=sys.stderr)
    print(_summary(mode=mode, batch_id=batch_id, status="failed", error=str(failure)).to_json())
    return 1
