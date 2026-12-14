"""Admin-only infrastructure settings validation."""

from __future__ import annotations

import re
import secrets
from pathlib import Path

import pytest
from pydantic import ValidationError

from canadian_buildings import env_file
from infra.settings import (
    ADMIN_ENV_NAMES,
    ADMIN_SECRET_ENV_NAMES,
    ENV_DAGSTER_DB,
    ENV_GARAGE_ADMIN_TOKEN,
    ENV_GARAGE_ADMIN_URL,
    ENV_GARAGE_RPC_SECRET,
    ENV_LAKEKEEPER_DB,
    ENV_LAKEKEEPER_PG_ENCRYPTION,
    ENV_MARQUEZ_DB,
    ENV_POSTGRES_SUPERUSER,
    GARAGE_ADMIN_URL_DEFAULT,
    AdminSettings,
    GarageAdminSettings,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def _secret() -> str:
    return secrets.token_hex(32)


def _env() -> dict[str, str]:
    return {
        ENV_GARAGE_ADMIN_URL: GARAGE_ADMIN_URL_DEFAULT,
        ENV_GARAGE_ADMIN_TOKEN: _secret(),
        ENV_GARAGE_RPC_SECRET: _secret(),
        ENV_POSTGRES_SUPERUSER: _secret(),
        ENV_LAKEKEEPER_DB: _secret(),
        ENV_DAGSTER_DB: _secret(),
        ENV_MARQUEZ_DB: _secret(),
        ENV_LAKEKEEPER_PG_ENCRYPTION: _secret(),
    }


def test_admin_settings_from_env() -> None:
    settings = AdminSettings.from_env(environ=_env())
    assert settings.garage.url == GARAGE_ADMIN_URL_DEFAULT
    assert HEX64_RE.fullmatch(settings.garage.rpc_secret.get_secret_value())
    assert settings.postgres.superuser_password.get_secret_value()
    assert settings.lakekeeper.pg_encryption_key.get_secret_value()


def test_admin_secrets_are_masked_in_repr() -> None:
    settings = AdminSettings.from_env(environ=_env())
    secret = settings.garage.token.get_secret_value()
    assert secret not in repr(settings)
    assert "**********" in repr(settings)


@pytest.mark.parametrize("value", ["0" * 63, "z" * 64])
def test_rejects_invalid_garage_rpc_secret(value: str) -> None:
    with pytest.raises(ValidationError):
        AdminSettings.from_env(environ={**_env(), ENV_GARAGE_RPC_SECRET: value})


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1:3903",
        "http://192.168.1.10:3903",
        "http://example.com:3903",
    ],
)
def test_rejects_non_local_garage_admin_url(url: str) -> None:
    with pytest.raises(ValidationError):
        AdminSettings.from_env(environ={**_env(), ENV_GARAGE_ADMIN_URL: url})


@pytest.mark.parametrize("name", ADMIN_SECRET_ENV_NAMES)
def test_requires_every_admin_secret(name: str) -> None:
    env = _env()
    env.pop(name)
    with pytest.raises(ValidationError):
        AdminSettings.from_env(environ=env)


def test_validation_error_does_not_leak_secret() -> None:
    bad_value = "definitely-not-a-64-hex-secret"
    with pytest.raises(ValidationError) as exc_info:
        AdminSettings.from_env(environ={**_env(), ENV_GARAGE_RPC_SECRET: bad_value})
    assert bad_value not in str(exc_info.value)


def test_admin_env_names_never_appear_in_src() -> None:
    for path in (REPO_ROOT / "src").rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        for name in ADMIN_ENV_NAMES:
            assert name not in source, f"{name} leaked into {path}"


def test_sandbox_defaults_validate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(env_file.ENV_FILE_ENV, raising=False)
    monkeypatch.delenv(ENV_GARAGE_ADMIN_URL, raising=False)
    monkeypatch.setattr(env_file, "is_sandbox", lambda: True)
    settings = AdminSettings.from_env()
    assert settings.garage.url == GARAGE_ADMIN_URL_DEFAULT
    assert HEX64_RE.fullmatch(settings.garage.rpc_secret.get_secret_value())
    assert settings.postgres.superuser_password.get_secret_value()


def test_admin_settings_are_frozen() -> None:
    settings = AdminSettings.from_env(environ=_env())
    with pytest.raises(ValidationError):
        settings.garage.url = "http://127.0.0.1:9999"  # type: ignore[misc]


def test_garage_admin_settings_from_env() -> None:
    settings = GarageAdminSettings.from_env(environ=_env())
    assert settings.url == GARAGE_ADMIN_URL_DEFAULT
    assert HEX64_RE.fullmatch(settings.rpc_secret.get_secret_value())


@pytest.mark.parametrize("name", [ENV_GARAGE_ADMIN_TOKEN, ENV_GARAGE_RPC_SECRET])
def test_garage_admin_settings_requires_each_secret(name: str) -> None:
    env = _env()
    env.pop(name)
    with pytest.raises(ValidationError):
        GarageAdminSettings.from_env(environ=env)


def test_garage_admin_settings_reads_explicit_env_file(tmp_path: Path) -> None:
    env_file = tmp_path / "infra.env"
    env_file.write_text(
        "\n".join(
            [
                f"{ENV_GARAGE_ADMIN_URL}={GARAGE_ADMIN_URL_DEFAULT}",
                f"{ENV_GARAGE_ADMIN_TOKEN}={_secret()}",
                f"{ENV_GARAGE_RPC_SECRET}={_secret()}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    settings = GarageAdminSettings.from_env(environ={}, env_file=env_file)

    assert settings.url == GARAGE_ADMIN_URL_DEFAULT
    assert HEX64_RE.fullmatch(settings.rpc_secret.get_secret_value())
