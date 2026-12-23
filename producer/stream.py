"""Loopback-only Redpanda publisher for synthetic property transactions.

The producer boundary cannot import ``canadian_buildings``, so the bootstrap
validator is duplicated from the runtime streaming settings instead of shared.
Only ``bootstrap.servers`` is configured; the local broker is unauthenticated
and no credential is read or printed.
"""

from __future__ import annotations

import ipaddress
import json
import math
import re
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final, Protocol
from urllib.parse import urlparse

from confluent_kafka import KafkaException

from .errors import DeliveryError, UsageError

DEFAULT_BROKER: Final = "127.0.0.1:19092"
ENV_BROKER: Final = "STREAMING_KAFKA_BOOTSTRAP_SERVERS"
DEFAULT_TOPIC: Final = "property_transactions"
DEFAULT_RATE: Final = 5.0
FLUSH_TIMEOUT_SECONDS: Final = 10.0

_TOPIC_PATTERN: Final = re.compile(r"^[A-Za-z0-9._-]+$")
_MAX_TOPIC_LENGTH: Final = 249


class KafkaProducer(Protocol):
    """Kafka producer boundary used by the CLI and its offline tests."""

    def produce(
        self,
        topic: str,
        *,
        key: bytes,
        value: bytes,
        callback: Callable[[object | None, object | None], None],
    ) -> None: ...

    def poll(self, timeout: float) -> int: ...

    def flush(self, timeout: float) -> int: ...


class ConfluentProducer:
    """Thin ``confluent_kafka.Producer`` wrapper with a typed boundary."""

    def __init__(self, broker: str) -> None:
        from confluent_kafka import Producer

        self._producer: Any = Producer({"bootstrap.servers": broker})

    def produce(
        self,
        topic: str,
        *,
        key: bytes,
        value: bytes,
        callback: Callable[[object | None, object | None], None],
    ) -> None:
        self._producer.produce(topic, key=key, value=value, callback=callback)

    def poll(self, timeout: float) -> int:
        return int(self._producer.poll(timeout))

    def flush(self, timeout: float) -> int:
        return int(self._producer.flush(timeout))


def validate_bootstrap_servers(value: str) -> str:
    """Return a normalized loopback-only Kafka bootstrap server list.

    Entries are comma-separated ``host:port`` pairs. Every host must resolve
    literally to loopback (``localhost``, ``127.0.0.1``, or ``::1``). URL
    schemes, credentials, paths, queries, and fragments are rejected so a stale
    or hostile env value cannot point the producer at a remote broker.
    """
    if "://" in value:
        raise UsageError("broker must not include a URL scheme")

    entries = [entry.strip() for entry in value.split(",")]
    if not value.strip() or any(not entry for entry in entries):
        raise UsageError("broker must be a non-empty host:port list")

    normalized: list[str] = []
    for entry in entries:
        try:
            parsed = urlparse(f"//{entry}")
        except ValueError:
            raise UsageError("broker entries must be bare host:port") from None
        if (
            parsed.scheme
            or parsed.path
            or parsed.params
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise UsageError("broker entries must be bare host:port")
        if parsed.hostname is None or not _loopback_host(parsed.hostname):
            raise UsageError("broker must use a loopback host")
        try:
            port = parsed.port
        except ValueError:
            raise UsageError("broker must include a valid port") from None
        if port is None or not 1 <= port <= 65535:
            raise UsageError("broker must include a valid port")
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        # Reject empty `?`/`#` suffixes and bracket garbage that urlparse
        # silently folds into the hostname instead of a path or query.
        if entry.lower() != f"{host}:{port}":
            raise UsageError("broker entries must be bare host:port")
        normalized.append(f"{host}:{port}")

    return ",".join(normalized)


def resolve_broker(cli_value: str | None, environ: Mapping[str, str]) -> str:
    """Resolve an explicit broker first, then the env var, then the default."""
    if cli_value is not None:
        return validate_bootstrap_servers(cli_value)
    value = environ.get(ENV_BROKER, "").strip()
    return validate_bootstrap_servers(value or DEFAULT_BROKER)


def validate_topic(topic: str) -> str:
    """Return a canonical Kafka topic name or raise ``UsageError``."""
    topic = topic.strip()
    if (
        not topic
        or len(topic) > _MAX_TOPIC_LENGTH
        or topic in {".", ".."}
        or _TOPIC_PATTERN.fullmatch(topic) is None
    ):
        raise UsageError("topic must be a non-empty Kafka topic name")
    return topic


def validate_rate(rate: float) -> float:
    """Return a positive, finite records-per-second rate or raise ``UsageError``."""
    if not math.isfinite(rate) or rate <= 0:
        raise UsageError("rate must be a positive, finite records-per-second value")
    return rate


def encode_record(record: Mapping[str, object]) -> tuple[bytes, bytes]:
    """Return the UTF-8 key and compact UTF-8 JSON value for ``record``."""
    transaction_id = record.get("transaction_id")
    if not isinstance(transaction_id, str) or not transaction_id.strip():
        raise DeliveryError("record is missing a usable transaction_id")
    key = transaction_id.encode("utf-8")
    value = json.dumps(
        record,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return key, value


def build_producer(broker: str) -> KafkaProducer:
    """Construct the real Kafka producer; tests inject a fake factory instead."""
    try:
        return ConfluentProducer(broker)
    except KafkaException as exc:
        raise DeliveryError(f"Kafka producer could not be created: {type(exc).__name__}") from None


def publish_records(
    records: Sequence[Mapping[str, object]],
    *,
    producer: KafkaProducer,
    topic: str,
    rate: float,
    sleep: Callable[[float], None] = time.sleep,
    flush_timeout: float = FLUSH_TIMEOUT_SECONDS,
) -> int:
    """Publish keyed UTF-8 JSON records and return the emitted count.

    Delivery is at-least-once. A callback error or a non-zero ``flush`` result
    raises ``DeliveryError`` after every record has been attempted; messages
    already delivered remain on the topic and downstream dedup owns idempotency.
    """
    interval = 1.0 / validate_rate(rate)
    errors: list[object] = []

    def on_delivery(error: object | None, _message: object | None) -> None:
        if error is not None:
            errors.append(error)

    emitted = 0
    try:
        for record in records:
            key, value = encode_record(record)
            producer.produce(topic, key=key, value=value, callback=on_delivery)
            producer.poll(0)
            emitted += 1
            if emitted < len(records):
                sleep(interval)
        remaining = producer.flush(timeout=flush_timeout)
    except KafkaException as exc:
        raise DeliveryError(f"Kafka producer failed: {type(exc).__name__}") from None
    except BufferError:
        raise DeliveryError("Kafka producer queue is full") from None

    if remaining != 0:
        raise DeliveryError(f"{remaining} message(s) were not delivered before the flush timeout")
    if errors:
        raise DeliveryError(f"{len(errors)} message(s) failed delivery")
    return emitted


def _loopback_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
