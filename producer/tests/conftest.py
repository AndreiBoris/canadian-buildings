"""Make the ``producer`` package importable and block real Kafka in tests."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import NoReturn

import pytest

from producer.tests.fakes import FakeProducer

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


@pytest.fixture
def fake_producer_factory() -> type[FakeProducer]:
    """Return the boundary double class so each test can configure it."""
    return FakeProducer


@pytest.fixture(autouse=True)
def _block_real_kafka(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail closed if a test reaches the real librdkafka producer.

    librdkafka opens C sockets outside Python's ``socket`` module, so a fake
    factory is the only hermetic way to keep ``make test-producer`` offline.
    """

    def fail(_broker: str) -> NoReturn:
        raise AssertionError("tests must inject producer_factory; real Kafka is forbidden")

    monkeypatch.setattr("producer.stream.build_producer", fail)
