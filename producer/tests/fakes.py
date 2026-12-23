"""Kafka boundary double shared by the producer tests."""

from __future__ import annotations

from collections.abc import Callable


class FakeProducer:
    """Record emitted messages and configurable delivery outcomes."""

    def __init__(
        self,
        *,
        flush_remaining: int = 0,
        delivery_error: object | None = None,
    ) -> None:
        self.calls: list[tuple[str, bytes, bytes]] = []
        self.polls: list[float] = []
        self.flushes: list[float] = []
        self.flush_remaining = flush_remaining
        self.delivery_error = delivery_error

    def produce(
        self,
        topic: str,
        *,
        key: bytes,
        value: bytes,
        callback: Callable[[object | None, object | None], None],
    ) -> None:
        self.calls.append((topic, key, value))
        if self.delivery_error is not None:
            callback(self.delivery_error, None)

    def poll(self, timeout: float) -> int:
        self.polls.append(timeout)
        return 0

    def flush(self, timeout: float) -> int:
        self.flushes.append(timeout)
        return self.flush_remaining
