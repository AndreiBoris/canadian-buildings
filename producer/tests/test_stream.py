"""Tests for the loopback-only Kafka publisher boundary."""

from __future__ import annotations

import json

import pytest

from producer.errors import DeliveryError, UsageError
from producer.generator import generate
from producer.stream import (
    DEFAULT_BROKER,
    ENV_BROKER,
    encode_record,
    publish_records,
    resolve_broker,
    validate_bootstrap_servers,
    validate_topic,
)
from producer.tests.fakes import FakeProducer


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("127.0.0.1:19092", "127.0.0.1:19092"),
        ("localhost:19092", "localhost:19092"),
        ("[::1]:19092", "[::1]:19092"),
        ("127.0.0.1:19092,127.0.0.1:19093", "127.0.0.1:19092,127.0.0.1:19093"),
        (
            " 127.0.0.1:19092 , localhost:19093 ",
            "127.0.0.1:19092,localhost:19093",
        ),
    ],
)
def test_validate_bootstrap_servers_accepts_loopback(value: str, expected: str) -> None:
    assert validate_bootstrap_servers(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        " ",
        "0.0.0.0:19092",
        "192.168.1.10:19092",
        "http://127.0.0.1:19092",
        "user:pass@127.0.0.1:19092",
        "127.0.0.1:19092/path",
        "127.0.0.1:19092?query=1",
        "127.0.0.1:19092#fragment",
        "127.0.0.1:19092?",
        "[::1:19092",
        "127.0.0.1]:19092",
        "evil.com[::1]:19092",
        "127.0.0.1",
        "127.0.0.1:0",
        "127.0.0.1:70000",
        "127.0.0.1:19092,,localhost:19092",
    ],
)
def test_validate_bootstrap_servers_rejects_non_loopback(value: str) -> None:
    with pytest.raises(UsageError):
        validate_bootstrap_servers(value)


def test_resolve_broker_uses_env_or_default() -> None:
    assert resolve_broker(None, {}) == DEFAULT_BROKER
    assert resolve_broker(None, {ENV_BROKER: "  "}) == DEFAULT_BROKER
    assert resolve_broker(None, {ENV_BROKER: "localhost:19092"}) == "localhost:19092"
    assert resolve_broker("localhost:19093", {ENV_BROKER: "127.0.0.1:19092"}) == "localhost:19093"


def test_validate_topic_accepts_default_and_rejects_invalid() -> None:
    assert validate_topic("property_transactions") == "property_transactions"
    for topic in ("", " ", ".", "..", "bad topic", "a/b", "x" * 250):
        with pytest.raises(UsageError):
            validate_topic(topic)


def test_encode_record_key_and_utf8_json() -> None:
    record = generate(count=1, seed=1)[0]
    record["deed_covenants_or_notes"] = "café note"

    key, value = encode_record(record)

    assert key == str(record["transaction_id"]).encode("utf-8")
    assert json.loads(value) == record
    assert "café".encode() in value


def test_encode_record_rejects_missing_transaction_id() -> None:
    with pytest.raises(DeliveryError, match="transaction_id"):
        encode_record({})
    with pytest.raises(DeliveryError, match="transaction_id"):
        encode_record({"transaction_id": "  "})


def test_publish_records_delivers_keyed_json(fake_producer_factory: type[FakeProducer]) -> None:
    records = generate(count=3, seed=2)
    producer = fake_producer_factory()

    emitted = publish_records(
        records,
        producer=producer,
        topic="property_transactions",
        rate=5.0,
        sleep=lambda _seconds: None,
    )

    assert emitted == 3
    assert producer.flushes == [10.0]
    assert producer.polls == [0.0, 0.0, 0.0]
    assert [key for _, key, _ in producer.calls] == [
        str(record["transaction_id"]).encode("utf-8") for record in records
    ]
    assert [json.loads(value) for _, _, value in producer.calls] == records
    assert {topic for topic, _, _ in producer.calls} == {"property_transactions"}


def test_publish_records_fails_on_delivery_callback_error(
    fake_producer_factory: type[FakeProducer],
) -> None:
    producer = fake_producer_factory(delivery_error=RuntimeError("boom"))

    with pytest.raises(DeliveryError, match="1 message"):
        publish_records(
            generate(count=1),
            producer=producer,
            topic="property_transactions",
            rate=5.0,
            sleep=lambda _seconds: None,
        )


def test_publish_records_fails_on_flush_remaining(
    fake_producer_factory: type[FakeProducer],
) -> None:
    producer = fake_producer_factory(flush_remaining=1)

    with pytest.raises(DeliveryError, match="not delivered"):
        publish_records(
            generate(count=1),
            producer=producer,
            topic="property_transactions",
            rate=5.0,
            sleep=lambda _seconds: None,
        )


def test_publish_records_paces_with_injected_sleep(
    fake_producer_factory: type[FakeProducer],
) -> None:
    sleeps: list[float] = []
    publish_records(
        generate(count=3),
        producer=fake_producer_factory(),
        topic="property_transactions",
        rate=2.0,
        sleep=sleeps.append,
    )
    assert sleeps == [0.5, 0.5]


def test_publish_records_rejects_nonpositive_rate(
    fake_producer_factory: type[FakeProducer],
) -> None:
    for rate in (0.0, -1.0, float("nan"), float("inf")):
        with pytest.raises(UsageError, match="rate"):
            publish_records(
                generate(count=1),
                producer=fake_producer_factory(),
                topic="property_transactions",
                rate=rate,
                sleep=lambda _seconds: None,
            )
