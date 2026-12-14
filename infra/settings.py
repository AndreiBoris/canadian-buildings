"""Admin-only infrastructure settings.

These values are never read by ``src/canadian_buildings/``. They are used by
local bootstrap tooling and the host-side Compose workflow that lands in later
Phase 1 tickets.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Final, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    SecretStr,
    StringConstraints,
)

from canadian_buildings.env_file import resolve_environ, sandbox_dummy_value

GARAGE_ADMIN_URL_DEFAULT: Final = "http://127.0.0.1:3903"

ENV_GARAGE_ADMIN_URL: Final = "GARAGE_ADMIN_URL"
ENV_GARAGE_ADMIN_TOKEN: Final = "GARAGE_ADMIN_TOKEN"
ENV_GARAGE_RPC_SECRET: Final = "GARAGE_RPC_SECRET"
ENV_POSTGRES_SUPERUSER: Final = "POSTGRES_SUPERUSER_PASSWORD"
ENV_LAKEKEEPER_DB: Final = "LAKEKEEPER_DB_PASSWORD"
ENV_DAGSTER_DB: Final = "DAGSTER_DB_PASSWORD"
ENV_MARQUEZ_DB: Final = "MARQUEZ_DB_PASSWORD"
ENV_LAKEKEEPER_PG_ENCRYPTION: Final = "LAKEKEEPER__PG_ENCRYPTION_KEY"

ADMIN_ENV_NAMES: Final = (
    ENV_GARAGE_ADMIN_URL,
    ENV_GARAGE_ADMIN_TOKEN,
    ENV_GARAGE_RPC_SECRET,
    ENV_POSTGRES_SUPERUSER,
    ENV_LAKEKEEPER_DB,
    ENV_DAGSTER_DB,
    ENV_MARQUEZ_DB,
    ENV_LAKEKEEPER_PG_ENCRYPTION,
)
ADMIN_SECRET_ENV_NAMES: Final = tuple(
    name for name in ADMIN_ENV_NAMES if name != ENV_GARAGE_ADMIN_URL
)

_LOCAL_GARAGE_URL = r"^http://(127\.0\.0\.1|localhost):[0-9]+$"
_HEX64_RE: Final = re.compile(r"^[0-9a-f]{64}$")


class SettingsModel(BaseModel):
    """Strict, immutable admin settings model that never echoes input."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


def _non_empty_secret(value: SecretStr) -> SecretStr:
    if not value.get_secret_value().strip():
        raise ValueError("secret must not be empty")
    return value


def _hex64_secret(value: SecretStr) -> SecretStr:
    if not _HEX64_RE.fullmatch(value.get_secret_value()):
        raise ValueError("secret must be 64 lowercase hex characters")
    return value


NonEmptySecret = Annotated[SecretStr, AfterValidator(_non_empty_secret)]
Hex64Secret = Annotated[SecretStr, AfterValidator(_hex64_secret)]
GarageAdminUrl = Annotated[
    str,
    StringConstraints(strip_whitespace=True, pattern=_LOCAL_GARAGE_URL),
]


class GarageAdminSettings(SettingsModel):
    """Garage admin API and cluster RPC credentials."""

    url: GarageAdminUrl = GARAGE_ADMIN_URL_DEFAULT
    token: NonEmptySecret
    rpc_secret: Hex64Secret

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        env_file: str | Path | None = None,
    ) -> Self:
        """Load Garage admin settings through ``resolve_environ``.

        Explicit ``environ`` wins over ``env_file``, which fills its gaps;
        otherwise ``os.environ`` wins over the resolved env-file hierarchy.
        Blank ``GARAGE_ADMIN_URL`` falls back to the local endpoint; both
        secrets are required. Inside sbx, implicit loading supplies
        deterministic dummy credentials.
        """
        env = resolve_environ(
            environ,
            env_file=env_file,
            sandbox_defaults=SANDBOX_DEFAULTS,
        )
        return cls(
            url=_env_value(env, ENV_GARAGE_ADMIN_URL, GARAGE_ADMIN_URL_DEFAULT),
            token=env.get(ENV_GARAGE_ADMIN_TOKEN, "").strip(),
            rpc_secret=env.get(ENV_GARAGE_RPC_SECRET, "").strip(),
        )


class PostgresAdminSettings(SettingsModel):
    """Postgres superuser and per-service role passwords."""

    superuser_password: NonEmptySecret
    lakekeeper_password: NonEmptySecret
    dagster_password: NonEmptySecret
    marquez_password: NonEmptySecret


class LakekeeperAdminSettings(SettingsModel):
    """Lakekeeper-only admin settings."""

    pg_encryption_key: NonEmptySecret


class AdminSettings(SettingsModel):
    """All admin-only infrastructure settings in one object."""

    garage: GarageAdminSettings
    postgres: PostgresAdminSettings
    lakekeeper: LakekeeperAdminSettings

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        env_file: str | Path | None = None,
    ) -> Self:
        """Load admin-only settings through ``resolve_environ``.

        ``environ`` wins over ``env_file``, which fills its gaps; otherwise
        ``os.environ`` wins over the resolved env-file hierarchy. Blank
        ``GARAGE_ADMIN_URL`` falls back to the local endpoint; every secret is
        required. Inside sbx, implicit loading supplies deterministic dummy
        credentials.
        """
        env = resolve_environ(
            environ,
            env_file=env_file,
            sandbox_defaults=SANDBOX_DEFAULTS,
        )
        return cls(
            garage=GarageAdminSettings(
                url=_env_value(env, ENV_GARAGE_ADMIN_URL, GARAGE_ADMIN_URL_DEFAULT),
                token=env.get(ENV_GARAGE_ADMIN_TOKEN, "").strip(),
                rpc_secret=env.get(ENV_GARAGE_RPC_SECRET, "").strip(),
            ),
            postgres=PostgresAdminSettings(
                superuser_password=env.get(ENV_POSTGRES_SUPERUSER, "").strip(),
                lakekeeper_password=env.get(ENV_LAKEKEEPER_DB, "").strip(),
                dagster_password=env.get(ENV_DAGSTER_DB, "").strip(),
                marquez_password=env.get(ENV_MARQUEZ_DB, "").strip(),
            ),
            lakekeeper=LakekeeperAdminSettings(
                pg_encryption_key=env.get(ENV_LAKEKEEPER_PG_ENCRYPTION, "").strip(),
            ),
        )


SANDBOX_DEFAULTS: Final = {name: sandbox_dummy_value(name) for name in ADMIN_SECRET_ENV_NAMES}


def _env_value(env: Mapping[str, str], name: str, default: str) -> str:
    value = env.get(name, "").strip()
    return value or default
