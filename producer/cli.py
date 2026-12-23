"""Command-line entrypoint for the isolated synthetic producer.

Modes share deterministic generation and optional chaos transforms:

* ``stdout`` (default) writes the existing pretty JSON array.
* ``backfill`` writes typed Zstd Parquet atomically.
* ``stream`` publishes keyed UTF-8 JSON to a loopback-only Redpanda broker.

Exit codes: ``0`` success, ``1`` delivery or output I/O failure, ``2`` usage or
validation error. Summaries and errors are PII-free and expected failures never
print a traceback.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Final

from .chaos import MODES, apply
from .errors import ProducerError, UsageError
from .generator import (
    DEFAULT_COUNT,
    DEFAULT_SEED,
    MAX_COUNT,
    MIN_COUNT,
    SOURCE_ID_BACKFILL,
    SOURCE_ID_STREAM,
    generate,
    to_json,
)

if TYPE_CHECKING:
    from .stream import KafkaProducer

ProducerFactory = Callable[[str], "KafkaProducer"]

_MODE_CHOICES: Final = ("stdout", "backfill", "stream")


def build_parser() -> argparse.ArgumentParser:
    """Return the parser for ``python -m producer`` and ``producer.generator``."""
    parser = argparse.ArgumentParser(
        prog="python -m producer",
        description="Emit deterministic synthetic property transactions (offline only).",
    )
    parser.add_argument(
        "--mode",
        choices=_MODE_CHOICES,
        default="stdout",
        help="output mode; defaults to stdout",
    )
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="stdout mode only: write the JSON array here instead of stdout",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="backfill mode only: required Zstd Parquet destination",
    )
    parser.add_argument(
        "--broker",
        default=None,
        help=(
            "stream mode only: loopback host:port list; defaults to "
            "STREAMING_KAFKA_BOOTSTRAP_SERVERS or 127.0.0.1:19092"
        ),
    )
    parser.add_argument(
        "--topic",
        default=None,
        help="stream mode only: Kafka topic; defaults to property_transactions",
    )
    parser.add_argument(
        "--rate",
        type=float,
        default=None,
        help="stream mode only: records per second; defaults to 5.0",
    )
    parser.add_argument(
        "--chaos",
        choices=MODES,
        default=None,
        help="inject one chaos transform before emitting (backfill and stream only)",
    )
    parser.add_argument(
        "--chaos-index",
        type=int,
        default=None,
        help="record index for --chaos; defaults to 0 when --chaos is set",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    producer_factory: ProducerFactory | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Run the producer CLI and return a process exit code.

    ``environ``, ``producer_factory``, and ``sleep`` are injection seams for
    hermetic tests. The real stream path resolves the broker through the env
    var, constructs a ``confluent_kafka`` producer, and paces with ``time.sleep``.
    """
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        _validate_args(args)
        source_id = SOURCE_ID_BACKFILL if args.mode == "backfill" else SOURCE_ID_STREAM
        records = generate(count=args.count, seed=args.seed, source_id=source_id)
        if args.chaos is not None:
            chaos_index = 0 if args.chaos_index is None else args.chaos_index
            records = apply(records, args.chaos, index=chaos_index)

        if args.mode == "stdout":
            return _run_stdout(args, records)
        if args.mode == "backfill":
            return _run_backfill(args, records)
        return _run_stream(
            args,
            records,
            environ=os.environ if environ is None else environ,
            producer_factory=producer_factory,
            sleep=sleep,
        )
    except ProducerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.exit_code
    except OSError as exc:
        print(f"error: {exc.strerror or type(exc).__name__}", file=sys.stderr)
        return 1


def _validate_args(args: argparse.Namespace) -> None:
    if not MIN_COUNT <= args.count <= MAX_COUNT:
        raise UsageError(f"count must be between {MIN_COUNT} and {MAX_COUNT}, got {args.count}")

    if args.mode == "backfill" and args.output is None:
        raise UsageError("--mode backfill requires --output")
    if args.mode != "backfill" and args.output is not None:
        raise UsageError("--output is only valid with --mode backfill")
    if args.mode != "stdout" and args.out is not None:
        raise UsageError("--out is only valid with --mode stdout")

    if args.mode == "stdout" and args.chaos is not None:
        raise UsageError(
            "--chaos is only valid with --mode backfill or stream; "
            "use python -m producer.chaos for stdout records"
        )
    if args.mode != "stream":
        for flag, value in (
            ("--broker", args.broker),
            ("--topic", args.topic),
            ("--rate", args.rate),
        ):
            if value is not None:
                raise UsageError(f"{flag} is only valid with --mode stream")

    if args.chaos is None:
        if args.chaos_index is not None:
            raise UsageError("--chaos-index requires --chaos")
        return

    chaos_index = 0 if args.chaos_index is None else args.chaos_index
    if not 0 <= chaos_index < args.count:
        raise UsageError(f"--chaos-index {chaos_index} is out of range for {args.count} record(s)")


def _run_stdout(args: argparse.Namespace, records: list[dict[str, object]]) -> int:
    payload = to_json(records)
    if args.out is None:
        sys.stdout.write(payload)
    else:
        args.out.write_text(payload, encoding="utf-8")
    return 0


def _run_backfill(args: argparse.Namespace, records: list[dict[str, object]]) -> int:
    from .backfill import write_parquet

    emitted = write_parquet(records, args.output)
    _write_summary(
        _build_summary(
            args,
            generated=args.count,
            emitted=emitted,
            source_id=SOURCE_ID_BACKFILL,
        )
    )
    return 0


def _run_stream(
    args: argparse.Namespace,
    records: list[dict[str, object]],
    *,
    environ: Mapping[str, str],
    producer_factory: ProducerFactory | None,
    sleep: Callable[[float], None],
) -> int:
    from .stream import (
        DEFAULT_RATE,
        DEFAULT_TOPIC,
        build_producer,
        publish_records,
        resolve_broker,
        validate_rate,
        validate_topic,
    )

    broker = resolve_broker(args.broker, environ)
    topic = validate_topic(DEFAULT_TOPIC if args.topic is None else args.topic)
    rate = validate_rate(DEFAULT_RATE if args.rate is None else args.rate)
    factory = build_producer if producer_factory is None else producer_factory
    producer = factory(broker)
    emitted = publish_records(
        records,
        producer=producer,
        topic=topic,
        rate=rate,
        sleep=sleep,
    )
    _write_summary(
        _build_summary(
            args,
            generated=args.count,
            emitted=emitted,
            source_id=SOURCE_ID_STREAM,
            broker=broker,
            topic=topic,
            rate=rate,
        )
    )
    return 0


def _build_summary(
    args: argparse.Namespace,
    *,
    generated: int,
    emitted: int,
    source_id: str,
    broker: str | None = None,
    topic: str | None = None,
    rate: float | None = None,
) -> dict[str, object]:
    summary: dict[str, object] = {
        "mode": args.mode,
        "generated": generated,
        "emitted": emitted,
        "source_id": source_id,
    }
    if args.chaos is not None:
        summary["chaos"] = args.chaos
    if args.mode == "backfill":
        summary["output"] = str(args.output)
    if broker is not None:
        summary["broker"] = broker
    if topic is not None:
        summary["topic"] = topic
    if rate is not None:
        summary["rate"] = rate
    return summary


def _write_summary(summary: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(summary, sort_keys=True) + "\n")
