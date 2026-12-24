"""Input seams for the transactions consumer: Redpanda, Parquet, and JSONL.

The stream loop is deliberately bounded: ``batch_size`` caps a micro-batch,
``max_messages`` caps the run, and ``idle_timeout`` ends a run that has drained.
No offsets are committed here; the caller commits only after both Iceberg
writes succeed.
"""

from __future__ import annotations

import builtins
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal, Protocol, cast

import pyarrow as pa
import pyarrow.parquet as pq
from confluent_kafka import Consumer, KafkaError

from canadian_buildings.ingest.modes import resolve_data_mode
from canadian_buildings.streaming.settings import StreamingSettings

from .errors import TransactionIngestError, TransactionInputError

type InputMode = Literal["stream", "backfill", "offline"]
type ExplicitInputMode = Literal["stream", "backfill"]

_BATCH_FILL_TIMEOUT_SECONDS: Final = 0.5


class KafkaErrorLike(Protocol):
    def code(self) -> int: ...

    def name(self) -> builtins.str: ...

    def str(self) -> builtins.str: ...


class MessageLike(Protocol):
    def error(self) -> KafkaErrorLike | None: ...

    def value(self) -> bytes | None: ...


class ConsumerLike(Protocol):
    def subscribe(self, topics: list[str]) -> None: ...

    def poll(self, timeout: float) -> MessageLike | None: ...

    def commit(self, **kwargs: Any) -> Any: ...

    def close(self) -> None: ...


@dataclass(frozen=True)
class ParquetInput:
    """An opened Parquet file plus its short display name for error messages."""

    file: pq.ParquetFile
    name: str


def resolve_input_mode(
    *,
    mode: ExplicitInputMode | None,
    offline: bool,
    environ: Mapping[str, str],
) -> InputMode:
    """Resolve the explicit mode, ``--offline``, and ``USE_FIXTURES``.

    An explicit ``--mode`` wins over ``USE_FIXTURES=true``; ``--offline`` wins
    over ``USE_FIXTURES=false``. Combining ``--offline`` with ``--mode`` is
    ambiguous and fails closed. With no mode and no fixture opt-in, the caller
    must choose rather than silently opening a broker connection.
    """
    data_mode = resolve_data_mode(offline=offline, environ=environ)
    if offline:
        if mode is not None:
            raise ValueError("--offline cannot be combined with --mode")
        return "offline"
    if mode is not None:
        return mode
    if data_mode == "fixtures":
        return "offline"
    raise ValueError("choose --mode stream|backfill, --offline, or USE_FIXTURES=true")


def build_consumer(settings: StreamingSettings) -> Consumer:
    """Return a manual-commit consumer that starts at the earliest offset."""
    return Consumer(
        {
            "bootstrap.servers": settings.bootstrap_servers,
            "group.id": settings.consumer_group,
            "enable.auto.commit": False,
            "auto.offset.reset": "earliest",
        }
    )


def stream_batches(
    consumer: ConsumerLike,
    *,
    batch_size: int,
    max_messages: int | None,
    idle_timeout: float,
) -> Iterator[list[MessageLike]]:
    """Yield bounded micro-batches until ``max_messages`` or the idle timeout.

    A ``None`` poll with an empty batch means the stream is idle, so the run
    ends. A ``None`` poll with a partial batch flushes it and then waits one
    full idle timeout for more data. ``_PARTITION_EOF`` is not data and is
    ignored; every other broker error fails the run.
    """
    received = 0
    batch: list[MessageLike] = []
    while max_messages is None or received < max_messages:
        if batch and len(batch) >= batch_size:
            yield batch
            received += len(batch)
            batch = []
            continue
        timeout = idle_timeout if not batch else min(idle_timeout, _BATCH_FILL_TIMEOUT_SECONDS)
        message = consumer.poll(timeout)
        if message is None:
            if batch:
                yield batch
                received += len(batch)
                batch = []
                continue
            return
        error = message.error()
        if error is not None:
            if error.code() == KafkaError._PARTITION_EOF:
                continue
            raise TransactionIngestError(f"Kafka error {error.name()}: {error.str()}")
        batch.append(message)
        if len(batch) >= batch_size or (
            max_messages is not None and received + len(batch) >= max_messages
        ):
            yield batch
            received += len(batch)
            batch = []
    if batch:
        yield batch


def require_input_file(path: Path) -> Path:
    """Return ``path`` if it is a regular file, else fail with exit ``2``."""
    if not path.is_file():
        raise TransactionInputError(f"input file does not exist: {path.name}")
    return path


def open_parquet_input(path: Path) -> ParquetInput:
    """Open and validate Parquet metadata before any catalog mutation."""
    try:
        return ParquetInput(file=pq.ParquetFile(path), name=path.name)
    except (OSError, ValueError, pa.ArrowException) as exc:
        raise TransactionInputError(
            f"cannot read Parquet input {path.name!r}: {type(exc).__name__}"
        ) from None


def read_backfill_batches(
    parquet_input: ParquetInput,
    *,
    batch_size: int,
) -> Iterator[list[Mapping[str, Any]]]:
    """Yield mappings from the opened Parquet file in bounded batches."""
    try:
        for batch in parquet_input.file.iter_batches(batch_size=batch_size):
            yield cast(list[Mapping[str, Any]], batch.to_pylist())
    except (OSError, ValueError, pa.ArrowException) as exc:
        raise TransactionInputError(
            f"cannot read Parquet input {parquet_input.name!r}: {type(exc).__name__}"
        ) from None


def read_offline_lines(path: Path) -> list[str]:
    """Read the committed JSONL fixture as raw lines.

    ``splitlines()`` ignores the trailing newline but preserves an interior
    blank line as ``""``, which the gateway quarantines as ``malformed_json``.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise TransactionInputError(
            f"cannot read offline fixture {path.name!r}: {type(exc).__name__}"
        ) from None
    return text.splitlines()
