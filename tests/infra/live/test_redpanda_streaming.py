"""Live Redpanda contract for the ``property_transactions`` transaction stream."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, Final

import pytest

from canadian_buildings.streaming.settings import StreamingSettings
from infra.bootstrap_redpanda import (
    BootstrapConfig,
    RedpandaAdminClient,
    TopicState,
    run_bootstrap,
)

pytestmark = [pytest.mark.infra, pytest.mark.infra_streaming]

PROPERTY_TOPIC: Final = "property_transactions"
PROBE_PREFIX: Final = "_verify_infra_"
POLL_SECONDS: Final = 0.5
DEADLINE_SECONDS: Final = 15.0


def _wait_for_topic(
    admin: RedpandaAdminClient,
    name: str,
    *,
    expected: TopicState | None,
) -> TopicState | None:
    deadline = time.monotonic() + DEADLINE_SECONDS
    state = admin.describe_topic(name, timeout=2.0)
    while time.monotonic() < deadline:
        if state == expected:
            return state
        time.sleep(POLL_SECONDS)
        state = admin.describe_topic(name, timeout=2.0)
    return state


def test_property_transactions_metadata_and_idempotent_bootstrap(
    streaming_settings: StreamingSettings,
) -> None:
    admin = RedpandaAdminClient(streaming_settings.bootstrap_servers)
    try:
        expected = TopicState(PROPERTY_TOPIC, 1, 1)
        assert _wait_for_topic(admin, PROPERTY_TOPIC, expected=expected) == expected

        report = run_bootstrap(
            BootstrapConfig(settings=streaming_settings),
            client=admin,
            timeout=10.0,
        )

        assert report.topic_created is False
        assert report.topic_verified is True
        assert report.mutations == 0
        assert admin.describe_topic(PROPERTY_TOPIC, timeout=2.0) == expected
    finally:
        admin.close()


def test_probe_topic_produce_consume_and_cleanup(
    streaming_settings: StreamingSettings,
) -> None:
    from confluent_kafka import Consumer, Producer

    admin = RedpandaAdminClient(streaming_settings.bootstrap_servers)
    probe = f"{PROBE_PREFIX}{uuid.uuid4().hex}"
    producer: Any | None = None
    consumer: Any | None = None
    payload = {"probe": probe, "value": "streaming-smoke"}

    try:
        admin.create_topic(
            probe,
            partitions=1,
            replication_factor=1,
            timeout=10.0,
        )
        assert _wait_for_topic(admin, probe, expected=TopicState(probe, 1, 1)) is not None

        delivery_errors: list[Any] = []

        def on_delivery(error: Any, _message: Any) -> None:
            if error is not None:
                delivery_errors.append(error)

        producer = Producer({"bootstrap.servers": streaming_settings.bootstrap_servers})
        producer.produce(
            probe,
            key="probe",
            value=json.dumps(payload),
            callback=on_delivery,
        )
        assert producer.flush(timeout=10.0) == 0
        assert delivery_errors == []

        consumer = Consumer(
            {
                "bootstrap.servers": streaming_settings.bootstrap_servers,
                "group.id": f"{streaming_settings.consumer_group}-{uuid.uuid4().hex}",
                "auto.offset.reset": "earliest",
                "enable.auto.commit": False,
            }
        )
        consumer.subscribe([probe])

        deadline = time.monotonic() + DEADLINE_SECONDS
        message = None
        while time.monotonic() < deadline:
            message = consumer.poll(POLL_SECONDS)
            if message is not None:
                break
        assert message is not None, "probe topic produced no consumable record"
        assert message.error() is None
        value = message.value()
        assert value is not None, "probe record has no value"
        assert json.loads(value) == payload
    finally:
        if consumer is not None:
            consumer.close()
        if producer is not None:
            producer.flush(timeout=10.0)
        admin.delete_topic(probe, timeout=10.0)
        assert _wait_for_topic(admin, probe, expected=None) is None
        admin.close()
