"""Runtime streaming settings validation and env precedence."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from canadian_buildings.env_file import parse_env_text
from canadian_buildings.streaming.settings import (
    CONSUMER_GROUP_DEFAULT,
    ENV_CONSUMER_GROUP,
    ENV_KAFKA_BOOTSTRAP_SERVERS,
    KAFKA_BOOTSTRAP_SERVERS_DEFAULT,
    PROPERTY_TRANSACTIONS_TOPIC,
    STREAMING_ENV_NAMES,
    StreamingSettings,
    validate_kafka_bootstrap_servers,
)
from infra.env_gen import MANAGED_KEYS, TEMPLATE_PATH


def test_defaults_lock_the_loopback_broker_and_canonical_topic() -> None:
    settings = StreamingSettings.from_env(environ={})

    assert settings.bootstrap_servers == KAFKA_BOOTSTRAP_SERVERS_DEFAULT
    assert settings.property_transactions_topic == PROPERTY_TRANSACTIONS_TOPIC
    assert settings.consumer_group == CONSUMER_GROUP_DEFAULT


def test_blank_values_fall_back_to_defaults() -> None:
    settings = StreamingSettings.from_env(
        environ={
            ENV_KAFKA_BOOTSTRAP_SERVERS: "",
            ENV_CONSUMER_GROUP: "   ",
        }
    )

    assert settings.bootstrap_servers == KAFKA_BOOTSTRAP_SERVERS_DEFAULT
    assert settings.consumer_group == CONSUMER_GROUP_DEFAULT


def test_from_env_reads_overrides() -> None:
    settings = StreamingSettings.from_env(
        environ={
            ENV_KAFKA_BOOTSTRAP_SERVERS: "127.0.0.1:19093",
            ENV_CONSUMER_GROUP: "custom-group",
        }
    )

    assert settings.bootstrap_servers == "127.0.0.1:19093"
    assert settings.consumer_group == "custom-group"


def test_explicit_environ_wins_and_env_file_fills_gaps(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text(
        f"{ENV_KAFKA_BOOTSTRAP_SERVERS}=localhost:19092\n{ENV_CONSUMER_GROUP}=file-group\n",
        encoding="utf-8",
    )

    settings = StreamingSettings.from_env(
        environ={ENV_KAFKA_BOOTSTRAP_SERVERS: "127.0.0.1:19094"},
        env_file=path,
    )

    assert settings.bootstrap_servers == "127.0.0.1:19094"
    assert settings.consumer_group == "file-group"


def test_process_environment_wins_over_env_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    path = tmp_path / ".env"
    path.write_text(
        f"{ENV_KAFKA_BOOTSTRAP_SERVERS}=localhost:19092\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(ENV_KAFKA_BOOTSTRAP_SERVERS, "127.0.0.1:19095")

    settings = StreamingSettings.from_env(env_file=path)

    assert settings.bootstrap_servers == "127.0.0.1:19095"


def test_from_env_reads_an_explicit_file(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text(
        f"{ENV_KAFKA_BOOTSTRAP_SERVERS}=localhost:19092\n{ENV_CONSUMER_GROUP}=file-group\n",
        encoding="utf-8",
    )

    settings = StreamingSettings.from_env(environ={}, env_file=path)

    assert settings.bootstrap_servers == "localhost:19092"
    assert settings.consumer_group == "file-group"


@pytest.mark.parametrize(
    "value",
    [
        "127.0.0.1:19092",
        "localhost:19092",
        "[::1]:19092",
        "127.0.0.1:19092,127.0.0.1:19093",
        " 127.0.0.1:19092 , localhost:19093 ",
    ],
)
def test_accepts_loopback_bootstrap_servers(value: str) -> None:
    normalized = validate_kafka_bootstrap_servers(value)
    assert normalized
    assert "://" not in normalized


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "0.0.0.0:19092",
        "192.168.1.10:19092",
        "broker.example:9092",
        "127.0.0.1",
        "127.0.0.1:19092/path",
        "127.0.0.1:19092?query=1",
        "user:pass@127.0.0.1:19092",
        "127.0.0.1:notaport",
        "127.0.0.1:70000",
        "127.0.0.1:19092,,localhost:19092",
        "http://127.0.0.1:19092",
        "PLAINTEXT://127.0.0.1:19092",
    ],
)
def test_rejects_non_loopback_or_malformed_bootstrap_servers(value: str) -> None:
    with pytest.raises(ValueError, match="kafka bootstrap servers"):
        validate_kafka_bootstrap_servers(value)


def test_rejects_non_canonical_topic() -> None:
    with pytest.raises(ValidationError):
        StreamingSettings.model_validate({"property_transactions_topic": "other_topic"})


def test_rejects_extra_fields() -> None:
    with pytest.raises(ValidationError):
        StreamingSettings.model_validate({"unknown": "value"})


def test_settings_are_frozen() -> None:
    settings = StreamingSettings.from_env(environ={})
    with pytest.raises(ValidationError):
        settings.consumer_group = "other"  # type: ignore[misc]


def test_streaming_env_names_are_not_managed_secrets() -> None:
    assert set(STREAMING_ENV_NAMES).isdisjoint({managed.name for managed in MANAGED_KEYS})


def test_env_example_declares_non_secret_defaults() -> None:
    values = parse_env_text(TEMPLATE_PATH.read_text(encoding="utf-8"))

    assert values[ENV_KAFKA_BOOTSTRAP_SERVERS] == KAFKA_BOOTSTRAP_SERVERS_DEFAULT
    assert values[ENV_CONSUMER_GROUP] == CONSUMER_GROUP_DEFAULT
    assert set(STREAMING_ENV_NAMES).isdisjoint({managed.name for managed in MANAGED_KEYS})
