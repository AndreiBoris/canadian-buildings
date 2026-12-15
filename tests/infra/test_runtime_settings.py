"""Runtime lakehouse settings validation."""

from __future__ import annotations

import re
import secrets
from pathlib import Path
from typing import cast

import pytest
from pydantic import ValidationError

from canadian_buildings import env_file
from canadian_buildings.lakehouse.settings import (
    BUCKET_LANDING,
    BUCKET_SERVING,
    BUCKET_WAREHOUSE,
    CATALOG_URI,
    ENV_CATALOG_URI,
    ENV_CATALOG_WAREHOUSE,
    ENV_LANDING_RW_ACCESS_KEY_ID,
    ENV_LANDING_RW_SECRET_ACCESS_KEY,
    ENV_S3_ENDPOINT,
    ENV_S3_REGION,
    ENV_SERVING_RW_ACCESS_KEY_ID,
    ENV_SERVING_RW_SECRET_ACCESS_KEY,
    ENV_WAREHOUSE_RW_ACCESS_KEY_ID,
    ENV_WAREHOUSE_RW_SECRET_ACCESS_KEY,
    RUNTIME_KEY_ENV_NAMES,
    RUNTIME_ROLES,
    S3_ENDPOINT,
    S3_REGION,
    LakehouseSettings,
    S3Role,
    ScopedKey,
)

ACCESS_KEY_RE = re.compile(r"^GK[0-9a-f]{24}$")


def _secret() -> str:
    return secrets.token_hex(32)


def _keys() -> dict[str, str]:
    return {
        ENV_LANDING_RW_ACCESS_KEY_ID: "GK" + "0" * 24,
        ENV_LANDING_RW_SECRET_ACCESS_KEY: _secret(),
        ENV_WAREHOUSE_RW_ACCESS_KEY_ID: "GK" + "1" * 24,
        ENV_WAREHOUSE_RW_SECRET_ACCESS_KEY: _secret(),
        ENV_SERVING_RW_ACCESS_KEY_ID: "GK" + "2" * 24,
        ENV_SERVING_RW_SECRET_ACCESS_KEY: _secret(),
    }


def _scoped_key() -> ScopedKey:
    return ScopedKey(
        access_key_id="GK" + "0" * 24,
        secret_access_key=_secret(),
    )


def _with_userinfo(host: str, user: str = "", password: str = "") -> str:
    userinfo = f"{user}:{password}" if user or password else ""
    return f"http://{userinfo}@{host}" if userinfo else f"http://{host}"


def test_defaults_lock_portability_invariants() -> None:
    settings = LakehouseSettings.from_env(environ=_keys())
    assert settings.s3_endpoint == S3_ENDPOINT
    assert settings.s3_region == S3_REGION
    assert settings.path_style
    assert settings.buckets.landing == BUCKET_LANDING
    assert settings.buckets.warehouse == BUCKET_WAREHOUSE
    assert settings.buckets.serving == BUCKET_SERVING
    assert settings.catalog.uri == CATALOG_URI
    assert settings.catalog.warehouse == BUCKET_WAREHOUSE


def test_from_env_reads_lakehouse_overrides() -> None:
    env = {
        **_keys(),
        ENV_S3_ENDPOINT: "http://127.0.0.1:3900",
        ENV_S3_REGION: "local",
        ENV_CATALOG_URI: "http://localhost:9999/catalog",
        ENV_CATALOG_WAREHOUSE: "warehouse",
    }
    settings = LakehouseSettings.from_env(environ=env)
    assert settings.s3_endpoint == "http://127.0.0.1:3900"
    assert settings.s3_region == "local"
    assert settings.catalog.uri == "http://localhost:9999/catalog"


def test_blank_lakehouse_values_fall_back_to_defaults() -> None:
    env = {
        **_keys(),
        ENV_S3_ENDPOINT: "",
        ENV_S3_REGION: "",
        ENV_CATALOG_URI: "",
        ENV_CATALOG_WAREHOUSE: "",
    }
    settings = LakehouseSettings.from_env(environ=env)
    assert settings.s3_endpoint == S3_ENDPOINT
    assert settings.s3_region == S3_REGION
    assert settings.catalog.uri == CATALOG_URI
    assert settings.catalog.warehouse == BUCKET_WAREHOUSE


def test_from_env_reads_an_explicit_file(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text(
        "".join(f"{key}={value}\n" for key, value in _keys().items()),
        encoding="utf-8",
    )
    settings = LakehouseSettings.from_env(environ={}, env_file=path)
    assert settings.warehouse_rw.access_key_id == "GK" + "1" * 24


@pytest.mark.parametrize(
    "region",
    ["us-east-1", "ca-central-1", "eu-west-2", "ap-southeast-1", "US-EAST-1", "CN-NORTH-1"],
)
def test_rejects_aws_regions(region: str) -> None:
    with pytest.raises(ValidationError):
        LakehouseSettings.from_env(environ={**_keys(), ENV_S3_REGION: region})


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://s3.local:3900",
        "http://s3.amazonaws.com:3900",
        "http://s3.local",
        "http://s3.local:3900/path",
        "http://s3.local:3900?x=1",
        "http://s3.local:3900#frag",
    ],
)
def test_rejects_invalid_s3_endpoints(endpoint: str) -> None:
    with pytest.raises(ValidationError):
        LakehouseSettings.from_env(environ={**_keys(), ENV_S3_ENDPOINT: endpoint})


@pytest.mark.parametrize(
    ("user", "password"),
    [
        pytest.param("user", "pass", id="user-and-password"),
        pytest.param("user", "", id="user-only"),
        pytest.param("", "secret", id="password-only"),
    ],
)
def test_rejects_s3_endpoint_credentials(user: str, password: str) -> None:
    endpoint = _with_userinfo("s3.local:3900", user, password)
    with pytest.raises(ValidationError):
        LakehouseSettings.from_env(environ={**_keys(), ENV_S3_ENDPOINT: endpoint})


@pytest.mark.parametrize(
    "endpoint",
    ["http://s3.local:8333", "http://127.0.0.1:9000", "http://localhost:3900"],
)
def test_accepts_any_port_on_a_local_s3_host(endpoint: str) -> None:
    settings = LakehouseSettings.from_env(environ={**_keys(), ENV_S3_ENDPOINT: endpoint})
    assert settings.s3_endpoint == endpoint


def test_trailing_slashes_are_normalized() -> None:
    settings = LakehouseSettings.from_env(
        environ={
            **_keys(),
            ENV_S3_ENDPOINT: "http://s3.local:3900/",
            ENV_CATALOG_URI: "http://127.0.0.1:8181/catalog/",
        }
    )
    assert settings.s3_endpoint == "http://s3.local:3900"
    assert settings.catalog.uri == "http://127.0.0.1:8181/catalog"


@pytest.mark.parametrize(
    "uri",
    [
        "https://127.0.0.1:8181/catalog",
        "http://example.com:8181/catalog",
        "http://127.0.0.1:8181/catalog?x=1",
        "http://127.0.0.1/catalog",
    ],
)
def test_rejects_invalid_catalog_uris(uri: str) -> None:
    with pytest.raises(ValidationError):
        LakehouseSettings.from_env(environ={**_keys(), ENV_CATALOG_URI: uri})


@pytest.mark.parametrize(
    ("user", "password"),
    [
        pytest.param("user", "pass", id="user-and-password"),
        pytest.param("user", "", id="user-only"),
        pytest.param("", "secret", id="password-only"),
    ],
)
def test_rejects_catalog_uri_credentials(user: str, password: str) -> None:
    uri = _with_userinfo("127.0.0.1:8181/catalog", user, password)
    with pytest.raises(ValidationError):
        LakehouseSettings.from_env(environ={**_keys(), ENV_CATALOG_URI: uri})


def test_rejects_non_canonical_catalog_warehouse() -> None:
    with pytest.raises(ValidationError):
        LakehouseSettings.from_env(environ={**_keys(), ENV_CATALOG_WAREHOUSE: "raw"})


def test_rejects_path_style_false() -> None:
    settings = LakehouseSettings.from_env(environ=_keys())
    with pytest.raises(ValidationError):
        LakehouseSettings.model_validate({**settings.model_dump(), "path_style": False})


def test_rejects_unknown_fields() -> None:
    settings = LakehouseSettings.from_env(environ=_keys())
    with pytest.raises(ValidationError):
        LakehouseSettings.model_validate({**settings.model_dump(), "extra": "x"})


def test_secrets_are_masked_in_repr() -> None:
    settings = LakehouseSettings.from_env(environ=_keys())
    secret = settings.landing_rw.secret_access_key.get_secret_value()
    assert secret not in repr(settings)
    assert "**********" in repr(settings)


def test_validation_error_does_not_leak_scoped_secret() -> None:
    secret = _secret()
    env = {
        **_keys(),
        ENV_LANDING_RW_SECRET_ACCESS_KEY: secret,
        ENV_S3_ENDPOINT: "https://s3.local:3900",
    }
    with pytest.raises(ValidationError) as exc_info:
        LakehouseSettings.from_env(environ=env)
    assert secret not in str(exc_info.value)


@pytest.mark.parametrize("name", RUNTIME_KEY_ENV_NAMES)
def test_from_env_requires_every_scoped_key(name: str) -> None:
    env = _keys()
    env.pop(name)
    with pytest.raises(ValidationError):
        LakehouseSettings.from_env(environ=env)


def test_sandbox_defaults_validate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(env_file.ENV_FILE_ENV, raising=False)
    for name in (ENV_S3_ENDPOINT, ENV_S3_REGION, ENV_CATALOG_URI, ENV_CATALOG_WAREHOUSE):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(env_file, "is_sandbox", lambda: True)
    settings = LakehouseSettings.from_env()
    assert ACCESS_KEY_RE.fullmatch(settings.landing_rw.access_key_id)
    assert len(settings.warehouse_rw.secret_access_key.get_secret_value()) == 64


def test_direct_construction_allows_scoped_keys() -> None:
    key = _scoped_key()
    settings = LakehouseSettings(
        landing_rw=key,
        warehouse_rw=key,
        serving_rw=key,
    )
    assert settings.path_style


@pytest.mark.parametrize("role", RUNTIME_ROLES)
def test_runtime_role_resolves_to_one_bucket_and_scoped_key(role: S3Role) -> None:
    env = _keys()
    settings = LakehouseSettings.from_env(environ=env)
    expected = {
        "landing_rw": (
            BUCKET_LANDING,
            settings.landing_rw,
            ENV_LANDING_RW_ACCESS_KEY_ID,
            ENV_LANDING_RW_SECRET_ACCESS_KEY,
        ),
        "warehouse_rw": (
            BUCKET_WAREHOUSE,
            settings.warehouse_rw,
            ENV_WAREHOUSE_RW_ACCESS_KEY_ID,
            ENV_WAREHOUSE_RW_SECRET_ACCESS_KEY,
        ),
        "serving_rw": (
            BUCKET_SERVING,
            settings.serving_rw,
            ENV_SERVING_RW_ACCESS_KEY_ID,
            ENV_SERVING_RW_SECRET_ACCESS_KEY,
        ),
    }
    bucket, key, access_env, secret_env = expected[role]

    assert settings.bucket_for(role) == bucket
    assert settings.scoped_key(role) == key
    assert settings.scoped_key(role).access_key_id == env[access_env]
    assert settings.scoped_key(role).secret_access_key.get_secret_value() == env[secret_env]


def test_runtime_roles_cover_each_bucket_once() -> None:
    settings = LakehouseSettings.from_env(environ=_keys())
    buckets = [settings.bucket_for(role) for role in RUNTIME_ROLES]

    assert len(buckets) == len(set(buckets))
    assert set(buckets) == {
        settings.buckets.landing,
        settings.buckets.warehouse,
        settings.buckets.serving,
    }


def test_runtime_key_env_names_cover_exactly_the_role_env_names() -> None:
    role_env_names = tuple(
        name
        for spec in RUNTIME_ROLES.values()
        for name in (spec.access_key_env, spec.secret_access_key_env)
    )

    assert tuple(RUNTIME_KEY_ENV_NAMES) == role_env_names
    assert len(RUNTIME_KEY_ENV_NAMES) == 2 * len(RUNTIME_ROLES)


@pytest.mark.parametrize("method", ["bucket_for", "scoped_key"])
def test_role_helpers_reject_unknown_roles(method: str) -> None:
    settings = LakehouseSettings.from_env(environ=_keys())

    with pytest.raises(ValueError, match="unknown S3 role"):
        getattr(settings, method)(cast(S3Role, "admin"))
