"""Runtime streaming settings for the ``property_transactions`` transaction stream.

Admin-only infrastructure configuration lives in ``infra/settings.py``. This
module never reads broker credentials, S3 keys, or Compose secrets: the local
Redpanda broker is loopback-only and unauthenticated.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Final, Literal, Self
from urllib.parse import urlparse

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    StringConstraints,
)

from canadian_buildings.env_file import resolve_environ

KAFKA_BOOTSTRAP_SERVERS_DEFAULT: Final = "127.0.0.1:19092"
PROPERTY_TRANSACTIONS_TOPIC: Final = "property_transactions"
# The default group name is a stable external identifier: renaming it resets
# committed offsets for every existing consumer. This rename happens before
# real transaction data or Phase 3 binds to the group; do not rename again.
CONSUMER_GROUP_DEFAULT: Final = "canadian-buildings-transactions"

ENV_KAFKA_BOOTSTRAP_SERVERS: Final = "STREAMING_KAFKA_BOOTSTRAP_SERVERS"
ENV_CONSUMER_GROUP: Final = "STREAMING_CONSUMER_GROUP"
STREAMING_ENV_NAMES: Final = (
    ENV_KAFKA_BOOTSTRAP_SERVERS,
    ENV_CONSUMER_GROUP,
)


class SettingsModel(BaseModel):
    """Strict, immutable settings model that never echoes input in errors."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
        validate_default=True,
    )


def _loopback_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_kafka_bootstrap_servers(value: str) -> str:
    """Return a normalized loopback-only Kafka bootstrap server list.

    Entries are comma-separated ``host:port`` pairs. Every host must resolve
    literally to loopback (``localhost``, ``127.0.0.1``, or ``::1``). URL
    schemes, credentials, paths, queries, and fragments are rejected so a
    stale or hostile env value cannot point the runtime at a remote broker.
    """
    if "://" in value:
        raise ValueError("kafka bootstrap servers must not include a URL scheme")

    entries = [entry.strip() for entry in value.split(",")]
    if not value.strip() or any(not entry for entry in entries):
        raise ValueError("kafka bootstrap servers must be a non-empty host:port list")

    normalized: list[str] = []
    for entry in entries:
        parsed = urlparse(f"//{entry}")
        if (
            parsed.scheme
            or parsed.path
            or parsed.params
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError("kafka bootstrap servers must be bare host:port entries")
        if parsed.hostname is None or not _loopback_host(parsed.hostname):
            raise ValueError("kafka bootstrap servers must use loopback hosts")
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("kafka bootstrap servers must include a valid port") from exc
        if port is None or not 1 <= port <= 65535:
            raise ValueError("kafka bootstrap servers must include a valid port")
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        normalized.append(f"{host}:{port}")

    return ",".join(normalized)


KafkaBootstrapServers = Annotated[str, AfterValidator(validate_kafka_bootstrap_servers)]
NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class StreamingSettings(SettingsModel):
    """Runtime broker, canonical topic, and consumer-group settings."""

    bootstrap_servers: KafkaBootstrapServers = KAFKA_BOOTSTRAP_SERVERS_DEFAULT
    property_transactions_topic: Literal["property_transactions"] = PROPERTY_TRANSACTIONS_TOPIC
    consumer_group: NonEmptyStr = CONSUMER_GROUP_DEFAULT

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        env_file: str | Path | None = None,
    ) -> Self:
        """Load streaming settings through ``resolve_environ``.

        Explicit ``environ`` wins over ``env_file``, which fills its gaps;
        otherwise ``os.environ`` wins over the resolved env-file hierarchy.
        Blank values fall back to the loopback broker, canonical topic, and
        default consumer group. There are no sandbox dummy defaults because
        every streaming setting is non-secret.
        """
        env = resolve_environ(environ, env_file=env_file)
        return cls(
            bootstrap_servers=_env_value(
                env,
                ENV_KAFKA_BOOTSTRAP_SERVERS,
                KAFKA_BOOTSTRAP_SERVERS_DEFAULT,
            ),
            consumer_group=_env_value(
                env,
                ENV_CONSUMER_GROUP,
                CONSUMER_GROUP_DEFAULT,
            ),
        )


def _env_value(env: Mapping[str, str], name: str, default: str) -> str:
    value = env.get(name, "").strip()
    return value or default
