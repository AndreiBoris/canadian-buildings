"""Idempotent Redpanda bootstrap for the Track B property-transactions topic.

The module is host-only tooling: ``make infra-bootstrap`` passes the shared env
file explicitly, and no credential is written to disk or printed. The broker is
loopback-only and unauthenticated.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol

from pydantic import ValidationError

from canadian_buildings.env_file import default_write_env_file
from canadian_buildings.streaming.settings import StreamingSettings

DEFAULT_TIMEOUT_SECONDS: Final = 60.0
RETRY_SLEEP_SECONDS: Final = 1.0
READINESS_ATTEMPTS: Final = 60
MAX_PING_TIMEOUT_SECONDS: Final = 2.0
TOPIC_PARTITIONS: Final = 1
TOPIC_REPLICATION_FACTOR: Final = 1

Clock = Callable[[], float]
Sleep = Callable[[float], None]


class BootstrapError(RuntimeError):
    """A sanitized bootstrap failure safe to print."""


class RedpandaUnavailable(BootstrapError):
    """The Redpanda broker could not be reached within the timeout."""


@dataclass(frozen=True)
class TopicState:
    """Observed topic metadata."""

    name: str
    partitions: int
    replication_factor: int


@dataclass(frozen=True)
class BootstrapConfig:
    """Resolved inputs for one bootstrap run."""

    settings: StreamingSettings


@dataclass
class BootstrapReport:
    """Secret-free summary of one bootstrap run."""

    topic_created: bool = False
    topic_verified: bool = False

    @property
    def mutations(self) -> int:
        """Return the number of mutating broker calls."""
        return int(self.topic_created)


class RedpandaAdmin(Protocol):
    """Boundary used by the bootstrap and its offline tests."""

    def ping(self, *, timeout: float) -> None: ...

    def describe_topic(self, name: str, *, timeout: float) -> TopicState | None: ...

    def create_topic(
        self,
        name: str,
        *,
        partitions: int,
        replication_factor: int,
        timeout: float,
    ) -> None: ...

    def delete_topic(self, name: str, *, timeout: float) -> None: ...

    def close(self) -> None: ...


class RedpandaAdminClient:
    """Minimal ``confluent_kafka`` admin wrapper with sanitized failures."""

    def __init__(self, bootstrap_servers: str) -> None:
        from confluent_kafka.admin import AdminClient

        self._admin: Any = AdminClient({"bootstrap.servers": bootstrap_servers})

    def _client(self) -> Any:
        if self._admin is None:
            raise BootstrapError("Redpanda admin client is closed")
        return self._admin

    @staticmethod
    def _kafka_error(exc: Exception) -> Any | None:
        from confluent_kafka import KafkaException

        if isinstance(exc, KafkaException) and exc.args:
            return exc.args[0]
        return None

    def ping(self, *, timeout: float) -> None:
        from confluent_kafka import KafkaException

        try:
            metadata = self._client().list_topics(timeout=timeout)
        except KafkaException as exc:
            raise RedpandaUnavailable(
                f"Redpanda metadata request failed: {type(exc).__name__}"
            ) from None
        if not metadata.brokers:
            raise RedpandaUnavailable("Redpanda reported no brokers")
        return

    def describe_topic(self, name: str, *, timeout: float) -> TopicState | None:
        from confluent_kafka import KafkaError, KafkaException

        try:
            # Deliberately cluster-wide: passing topic=name makes Redpanda
            # auto-create the topic on metadata lookup.
            metadata = self._client().list_topics(timeout=timeout)
        except KafkaException as exc:
            raise RedpandaUnavailable(
                f"Redpanda metadata request failed: {type(exc).__name__}"
            ) from None

        topic = metadata.topics.get(name)
        if topic is None:
            return None
        if topic.error is not None:
            if topic.error.code() == KafkaError.UNKNOWN_TOPIC_OR_PART:
                return None
            raise RedpandaUnavailable(f"Redpanda topic metadata failed: {topic.error.str()}")
        if not topic.partitions:
            raise BootstrapError(f"topic {name!r} has no partitions")

        replication_factors = {len(partition.replicas) for partition in topic.partitions.values()}
        if len(replication_factors) != 1:
            raise BootstrapError(f"topic {name!r} has mixed replication factors")
        return TopicState(
            name=name,
            partitions=len(topic.partitions),
            replication_factor=replication_factors.pop(),
        )

    def create_topic(
        self,
        name: str,
        *,
        partitions: int,
        replication_factor: int,
        timeout: float,
    ) -> None:
        from confluent_kafka import KafkaError, KafkaException
        from confluent_kafka.admin import NewTopic

        future = self._client().create_topics(
            [
                NewTopic(
                    name,
                    num_partitions=partitions,
                    replication_factor=replication_factor,
                )
            ],
            operation_timeout=timeout,
        )[name]
        try:
            future.result(timeout=timeout)
        except KafkaException as exc:
            error = self._kafka_error(exc)
            if error is not None and error.code() == KafkaError.TOPIC_ALREADY_EXISTS:
                return
            message = error.str() if error is not None else type(exc).__name__
            raise BootstrapError(f"topic creation failed: {message}") from None

    def delete_topic(self, name: str, *, timeout: float) -> None:
        from confluent_kafka import KafkaError, KafkaException

        future = self._client().delete_topics([name], operation_timeout=timeout)[name]
        try:
            future.result(timeout=timeout)
        except KafkaException as exc:
            error = self._kafka_error(exc)
            if error is not None and error.code() == KafkaError.UNKNOWN_TOPIC_OR_PART:
                return
            message = error.str() if error is not None else type(exc).__name__
            raise BootstrapError(f"topic deletion failed: {message}") from None

    def close(self) -> None:
        # confluent_kafka.admin.AdminClient has no close(); drop the reference
        # so the bootstrap never calls a method the library does not provide.
        self._admin = None


def load_config(*, env_file: Path | None) -> BootstrapConfig:
    """Load one authoritative env file and validate the streaming settings.

    ``environ={}`` is deliberate: the resolved file, not ambient shell exports,
    supplies every value. The default file is the shared write path used by
    ``make infra-env``.
    """
    resolved = (env_file or default_write_env_file()).expanduser()
    if not resolved.is_file():
        raise BootstrapError(f"env file not found: {resolved}; run 'make infra-env'")
    return BootstrapConfig(
        settings=StreamingSettings.from_env(environ={}, env_file=resolved),
    )


def _remaining(deadline: float, clock: Clock) -> float:
    remaining = deadline - clock()
    if remaining <= 0:
        raise RedpandaUnavailable("Redpanda readiness timed out")
    return remaining


def wait_for_broker(
    client: RedpandaAdmin,
    *,
    sleep: Sleep,
    clock: Clock,
    timeout: float,
    attempts: int = READINESS_ATTEMPTS,
) -> None:
    """Wait for broker metadata within a real wall-clock deadline."""
    deadline = clock() + timeout
    for attempt in range(attempts):
        remaining = _remaining(deadline, clock)
        try:
            client.ping(timeout=min(MAX_PING_TIMEOUT_SECONDS, remaining))
        except RedpandaUnavailable:
            remaining = deadline - clock()
            if remaining <= 0 or attempt == attempts - 1:
                raise
            sleep(min(RETRY_SLEEP_SECONDS, remaining))
            continue
        return
    raise RedpandaUnavailable("Redpanda readiness timed out")


def _describe_within(
    client: RedpandaAdmin,
    name: str,
    *,
    deadline: float,
    clock: Clock,
) -> TopicState | None:
    remaining = _remaining(deadline, clock)
    return client.describe_topic(name, timeout=min(MAX_PING_TIMEOUT_SECONDS, remaining))


def ensure_topic(
    client: RedpandaAdmin,
    config: BootstrapConfig,
    report: BootstrapReport,
    *,
    sleep: Sleep,
    clock: Clock,
    timeout: float,
) -> TopicState:
    """Create or verify the canonical topic, polling through controller lag."""
    deadline = clock() + timeout
    name = config.settings.property_transactions_topic
    state = _describe_within(client, name, deadline=deadline, clock=clock)

    if state is None:
        remaining = _remaining(deadline, clock)
        client.create_topic(
            name,
            partitions=TOPIC_PARTITIONS,
            replication_factor=TOPIC_REPLICATION_FACTOR,
            timeout=min(MAX_PING_TIMEOUT_SECONDS, remaining),
        )
        report.topic_created = True
        while True:
            state = _describe_within(client, name, deadline=deadline, clock=clock)
            if state is not None:
                break
            remaining = _remaining(deadline, clock)
            sleep(min(RETRY_SLEEP_SECONDS, remaining))

    if state is None:
        raise BootstrapError(f"topic {name!r} is missing after create")
    expected = (TOPIC_PARTITIONS, TOPIC_REPLICATION_FACTOR)
    observed = (state.partitions, state.replication_factor)
    if observed != expected:
        raise BootstrapError(
            f"topic {name!r} metadata is {observed}; expected {expected}. "
            "Reset streaming with 'make infra-reset INFRA_PROFILES=streaming'."
        )
    report.topic_verified = True
    return state


def run_bootstrap(
    config: BootstrapConfig,
    *,
    client: RedpandaAdmin | None = None,
    sleep: Sleep = time.sleep,
    clock: Clock = time.monotonic,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    attempts: int = READINESS_ATTEMPTS,
) -> BootstrapReport:
    """Converge Redpanda to the Phase 2 streaming contract."""
    if timeout <= 0:
        raise BootstrapError("timeout must be positive")

    admin = client
    owns_client = admin is None
    if admin is None:
        admin = RedpandaAdminClient(config.settings.bootstrap_servers)
    report = BootstrapReport()
    try:
        deadline = clock() + timeout
        wait_for_broker(
            admin,
            sleep=sleep,
            clock=clock,
            timeout=max(0.0, deadline - clock()),
            attempts=attempts,
        )
        ensure_topic(
            admin,
            config,
            report,
            sleep=sleep,
            clock=clock,
            timeout=max(0.0, deadline - clock()),
        )
        return report
    finally:
        if owns_client:
            admin.close()


def _summary(report: BootstrapReport, settings: StreamingSettings) -> str:
    return (
        "redpanda-bootstrap: "
        f"broker={settings.bootstrap_servers}, "
        f"topic={settings.property_transactions_topic}, "
        f"partitions={TOPIC_PARTITIONS}, "
        f"replication={TOPIC_REPLICATION_FACTOR}, "
        f"state={'created' if report.topic_created else 'current'}, "
        f"mutations={report.mutations}"
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the Redpanda bootstrap CLI.

    The env file is authoritative; missing or invalid settings fail closed with
    a sanitized message. A successful run exits 0 and prints a secret-free
    summary; failures exit 1 without a traceback.
    """
    parser = argparse.ArgumentParser(
        description="Idempotently create and verify the property_transactions topic.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Shared env file (default: the write path used by make infra-env).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="Broker readiness and topic convergence budget in seconds.",
    )
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        print("error: --timeout must be positive", file=sys.stderr)
        return 1

    try:
        config = load_config(env_file=args.env_file)
        report = run_bootstrap(config, timeout=args.timeout)
    except (BootstrapError, ValidationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(_summary(report, config.settings))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
