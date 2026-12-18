"""Offline contract tests for the Redpanda topic bootstrapper."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from canadian_buildings.streaming.settings import (
    ENV_CONSUMER_GROUP,
    ENV_KAFKA_BOOTSTRAP_SERVERS,
)
from infra import bootstrap_redpanda
from infra.bootstrap_redpanda import (
    BootstrapConfig,
    BootstrapError,
    RedpandaUnavailable,
    TopicState,
    _summary,
    ensure_topic,
    load_config,
    run_bootstrap,
    wait_for_broker,
)

PROPERTY_TOPIC = "property_transactions"


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeAdmin:
    def __init__(
        self,
        topics: dict[str, TopicState] | None = None,
        *,
        ping_failures: int = 0,
        missing_after_create: int = 0,
    ) -> None:
        self.topics = dict(topics or {})
        self.ping_failures = ping_failures
        self.missing_after_create = missing_after_create
        self.create_calls: list[tuple[str, int, int]] = []
        self.delete_calls: list[str] = []
        self.closed = False

    def ping(self, *, timeout: float) -> None:
        if self.ping_failures:
            self.ping_failures -= 1
            raise RedpandaUnavailable("broker unavailable")

    def describe_topic(self, name: str, *, timeout: float) -> TopicState | None:
        if self.missing_after_create > 0:
            self.missing_after_create -= 1
            return None
        return self.topics.get(name)

    def create_topic(
        self,
        name: str,
        *,
        partitions: int,
        replication_factor: int,
        timeout: float,
    ) -> None:
        self.create_calls.append((name, partitions, replication_factor))
        self.topics[name] = TopicState(name, partitions, replication_factor)

    def delete_topic(self, name: str, *, timeout: float) -> None:
        self.delete_calls.append(name)
        self.topics.pop(name, None)

    def close(self) -> None:
        self.closed = True


def _config(tmp_path: Path, *, broker: str = "127.0.0.1:19092") -> BootstrapConfig:
    path = tmp_path / ".env"
    path.write_text(
        f"{ENV_KAFKA_BOOTSTRAP_SERVERS}={broker}\n{ENV_CONSUMER_GROUP}=test-group\n",
        encoding="utf-8",
    )
    return load_config(env_file=path)


def _sleep(clock: FakeClock, calls: list[float]) -> Callable[[float], None]:
    def sleep(seconds: float) -> None:
        calls.append(seconds)
        clock.advance(seconds)

    return sleep


def test_load_config_uses_the_env_file_not_ambient_exports(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(ENV_KAFKA_BOOTSTRAP_SERVERS, "192.168.1.10:9092")
    config = _config(tmp_path)

    assert config.settings.bootstrap_servers == "127.0.0.1:19092"


def test_load_config_rejects_a_missing_env_file(tmp_path: Path) -> None:
    with pytest.raises(BootstrapError):
        load_config(env_file=tmp_path / "missing.env")


def test_run_bootstrap_creates_the_topic_once(tmp_path: Path) -> None:
    config = _config(tmp_path)
    client = FakeAdmin()

    report = run_bootstrap(config, client=client, clock=FakeClock(), sleep=lambda _: None)

    assert report.topic_created
    assert report.topic_verified
    assert report.mutations == 1
    assert client.create_calls == [(PROPERTY_TOPIC, 1, 1)]
    assert client.topics[PROPERTY_TOPIC] == TopicState(PROPERTY_TOPIC, 1, 1)


def test_run_bootstrap_rerun_is_a_zero_mutation_no_op(tmp_path: Path) -> None:
    config = _config(tmp_path)
    client = FakeAdmin()

    first = run_bootstrap(config, client=client, clock=FakeClock(), sleep=lambda _: None)
    second = run_bootstrap(config, client=client, clock=FakeClock(), sleep=lambda _: None)

    assert first.mutations == 1
    assert second.mutations == 0
    assert second.topic_created is False
    assert second.topic_verified is True
    assert len(client.create_calls) == 1


def test_wait_for_broker_retries_then_succeeds() -> None:
    clock = FakeClock()
    sleeps: list[float] = []
    client = FakeAdmin(ping_failures=2)

    wait_for_broker(
        client,
        sleep=_sleep(clock, sleeps),
        clock=clock,
        timeout=10.0,
    )

    assert sleeps == [1.0, 1.0]


def test_wait_for_broker_enforces_a_sub_second_deadline() -> None:
    clock = FakeClock()
    sleeps: list[float] = []
    client = FakeAdmin(ping_failures=100)

    with pytest.raises(RedpandaUnavailable):
        wait_for_broker(
            client,
            sleep=_sleep(clock, sleeps),
            clock=clock,
            timeout=0.5,
            attempts=60,
        )

    assert clock.now >= 0.5
    assert sleeps == [0.5]


def test_ensure_topic_polls_through_controller_lag(tmp_path: Path) -> None:
    config = _config(tmp_path)
    clock = FakeClock()
    sleeps: list[float] = []
    client = FakeAdmin(missing_after_create=2)

    report = bootstrap_redpanda.BootstrapReport()
    state = ensure_topic(
        client,
        config,
        report,
        sleep=_sleep(clock, sleeps),
        clock=clock,
        timeout=5.0,
    )

    assert state == TopicState(PROPERTY_TOPIC, 1, 1)
    assert report.topic_created is True
    assert sleeps == [1.0]


def test_existing_topic_metadata_drift_fails_closed(tmp_path: Path) -> None:
    config = _config(tmp_path)
    client = FakeAdmin(
        {PROPERTY_TOPIC: TopicState(PROPERTY_TOPIC, 3, 1)},
    )

    with pytest.raises(BootstrapError, match="metadata"):
        run_bootstrap(config, client=client, clock=FakeClock(), sleep=lambda _: None)

    assert client.create_calls == []


def test_main_rejects_nonpositive_timeout(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / ".env"
    path.write_text(f"{ENV_KAFKA_BOOTSTRAP_SERVERS}=127.0.0.1:19092\n", encoding="utf-8")

    assert bootstrap_redpanda.main(["--env-file", str(path), "--timeout", "0"]) == 1
    assert "--timeout" in capsys.readouterr().err


def test_main_validation_error_hides_the_input(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / ".env"
    path.write_text(
        f"{ENV_KAFKA_BOOTSTRAP_SERVERS}=http://127.0.0.1:19092\n",
        encoding="utf-8",
    )

    assert bootstrap_redpanda.main(["--env-file", str(path)]) == 1
    captured = capsys.readouterr()
    assert "Traceback" not in captured.err
    assert "http://127.0.0.1:19092" not in captured.err


def test_main_catches_unavailable_without_traceback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / ".env"
    path.write_text(f"{ENV_KAFKA_BOOTSTRAP_SERVERS}=127.0.0.1:19092\n", encoding="utf-8")

    def unavailable(*args: Any, **kwargs: Any) -> bootstrap_redpanda.BootstrapReport:
        raise RedpandaUnavailable("Redpanda is unreachable")

    monkeypatch.setattr(bootstrap_redpanda, "run_bootstrap", unavailable)

    assert bootstrap_redpanda.main(["--env-file", str(path)]) == 1
    captured = capsys.readouterr()
    assert "error:" in captured.err
    assert "Traceback" not in captured.err


def test_summary_is_one_secret_free_line(tmp_path: Path) -> None:
    config = _config(tmp_path)
    report = bootstrap_redpanda.BootstrapReport(topic_created=True, topic_verified=True)

    summary = _summary(report, config.settings)

    assert "\n" not in summary
    assert "broker=127.0.0.1:19092" in summary
    assert "topic=property_transactions" in summary
    assert "mutations=1" in summary
