"""Runtime lakehouse settings shared by every downstream phase.

Admin-only configuration lives in ``infra/settings.py``. This module never reads
Garage admin tokens, Postgres superuser passwords, or Lakekeeper encryption keys.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Final, Literal, Self, cast
from urllib.parse import urlparse

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
)

from canadian_buildings.env_file import resolve_environ, sandbox_dummy_value

S3_ENDPOINT: Final = "http://s3.local:3900"
S3_REGION: Final = "garage"
CATALOG_URI: Final = "http://127.0.0.1:8181/catalog"
BUCKET_LANDING: Final = "landing"
BUCKET_WAREHOUSE: Final = "warehouse"
BUCKET_SERVING: Final = "serving"

ENV_S3_ENDPOINT: Final = "LAKEHOUSE_S3_ENDPOINT"
ENV_S3_REGION: Final = "LAKEHOUSE_S3_REGION"
ENV_CATALOG_URI: Final = "LAKEHOUSE_CATALOG_URI"
ENV_CATALOG_WAREHOUSE: Final = "LAKEHOUSE_CATALOG_WAREHOUSE"
ENV_LANDING_RW_ACCESS_KEY_ID: Final = "LANDING_RW_ACCESS_KEY_ID"
ENV_LANDING_RW_SECRET_ACCESS_KEY: Final = "LANDING_RW_SECRET_ACCESS_KEY"
ENV_WAREHOUSE_RW_ACCESS_KEY_ID: Final = "WAREHOUSE_RW_ACCESS_KEY_ID"
ENV_WAREHOUSE_RW_SECRET_ACCESS_KEY: Final = "WAREHOUSE_RW_SECRET_ACCESS_KEY"
ENV_SERVING_RW_ACCESS_KEY_ID: Final = "SERVING_RW_ACCESS_KEY_ID"
ENV_SERVING_RW_SECRET_ACCESS_KEY: Final = "SERVING_RW_SECRET_ACCESS_KEY"

S3Role = Literal["landing_rw", "warehouse_rw", "serving_rw"]


@dataclass(frozen=True)
class RuntimeRoleSpec:
    """Canonical bucket and env-var names for one runtime S3 role."""

    bucket: str
    access_key_env: str
    secret_access_key_env: str


RUNTIME_ROLES: Final[dict[S3Role, RuntimeRoleSpec]] = {
    "landing_rw": RuntimeRoleSpec(
        BUCKET_LANDING,
        ENV_LANDING_RW_ACCESS_KEY_ID,
        ENV_LANDING_RW_SECRET_ACCESS_KEY,
    ),
    "warehouse_rw": RuntimeRoleSpec(
        BUCKET_WAREHOUSE,
        ENV_WAREHOUSE_RW_ACCESS_KEY_ID,
        ENV_WAREHOUSE_RW_SECRET_ACCESS_KEY,
    ),
    "serving_rw": RuntimeRoleSpec(
        BUCKET_SERVING,
        ENV_SERVING_RW_ACCESS_KEY_ID,
        ENV_SERVING_RW_SECRET_ACCESS_KEY,
    ),
}

RUNTIME_KEY_ENV_NAMES: Final = tuple(
    name
    for spec in RUNTIME_ROLES.values()
    for name in (spec.access_key_env, spec.secret_access_key_env)
)

_AWS_REGION_RE: Final = re.compile(
    r"^(?:us|ca|eu|ap|sa|me|af|il|mx|cn)-(?:gov-|iso-|isob-)?[a-z]+-\d+$",
    re.IGNORECASE,
)
_LOCAL_S3_HOSTS: Final = frozenset({"s3.local", "127.0.0.1", "localhost"})
_LOOPBACK_HOSTS: Final = frozenset({"127.0.0.1", "localhost"})


def _runtime_role_spec(role: str) -> RuntimeRoleSpec:
    if role not in RUNTIME_ROLES:
        raise ValueError(f"unknown S3 role {role!r}; expected one of {tuple(RUNTIME_ROLES)}")
    return RUNTIME_ROLES[role]


class SettingsModel(BaseModel):
    """Strict, immutable settings model that never echoes input in errors."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


def _non_empty_secret(value: SecretStr) -> SecretStr:
    if not value.get_secret_value().strip():
        raise ValueError("secret must not be empty")
    return value


NonEmptySecret = Annotated[SecretStr, AfterValidator(_non_empty_secret)]
AccessKeyId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def validate_s3_endpoint(value: str) -> str:
    """Return a normalized local S3 endpoint or raise ``ValueError``."""
    value = value.strip()
    parsed = urlparse(value)
    if parsed.scheme != "http" or parsed.hostname not in _LOCAL_S3_HOSTS:
        raise ValueError("s3_endpoint must be an http endpoint on a local S3 host")
    if parsed.port is None:
        raise ValueError("s3_endpoint must include a port")
    if (
        parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("s3_endpoint must not include a path, query, or credentials")
    return value.rstrip("/")


def _validate_s3_region(value: str) -> str:
    """Reject AWS regions so clients use Garage, not an AWS partition.

    Garage checks the region header against its configured ``garage`` region,
    and AWS-shaped names trigger partition detection in DuckDB/Lakekeeper.
    """
    region = value.strip()
    if not region:
        raise ValueError("s3_region must not be empty")
    if _AWS_REGION_RE.match(region):
        raise ValueError("s3_region must not be an AWS region")
    return region


def _validate_catalog_uri(value: str) -> str:
    value = value.strip()
    parsed = urlparse(value)
    if parsed.scheme != "http" or parsed.hostname not in _LOOPBACK_HOSTS:
        raise ValueError("catalog.uri must be an http loopback URL")
    if parsed.port is None:
        raise ValueError("catalog.uri must include a port")
    if (
        parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("catalog.uri must not include credentials, a query, or a fragment")
    return value.rstrip("/")


S3Endpoint = Annotated[str, AfterValidator(validate_s3_endpoint)]
S3Region = Annotated[str, AfterValidator(_validate_s3_region)]
CatalogUri = Annotated[str, AfterValidator(_validate_catalog_uri)]


class ScopedKey(SettingsModel):
    """One bucket-scoped S3 access key pair."""

    access_key_id: AccessKeyId
    secret_access_key: NonEmptySecret


class BucketNames(SettingsModel):
    """Canonical bucket names; these are not configurable."""

    landing: Literal["landing"] = BUCKET_LANDING
    warehouse: Literal["warehouse"] = BUCKET_WAREHOUSE
    serving: Literal["serving"] = BUCKET_SERVING


class CatalogSettings(SettingsModel):
    """Lakekeeper REST catalog endpoint and warehouse."""

    uri: CatalogUri = CATALOG_URI
    warehouse: Literal["warehouse"] = BUCKET_WAREHOUSE


class LakehouseSettings(SettingsModel):
    """Runtime storage and catalog settings for every lakehouse consumer."""

    s3_endpoint: S3Endpoint = S3_ENDPOINT
    s3_region: S3Region = S3_REGION
    path_style: Literal[True] = True
    buckets: BucketNames = Field(default_factory=BucketNames)
    catalog: CatalogSettings = Field(default_factory=CatalogSettings)
    landing_rw: ScopedKey
    warehouse_rw: ScopedKey
    serving_rw: ScopedKey

    def bucket_for(self, role: S3Role) -> str:
        """Return the canonical bucket name for a runtime role."""
        return _runtime_role_spec(role).bucket

    def scoped_key(self, role: S3Role) -> ScopedKey:
        """Return the loaded bucket-scoped key pair for a runtime role.

        ``RUNTIME_ROLES`` keys are the ``LakehouseSettings`` field names, so the
        role doubles as the attribute name. Unknown roles raise ``ValueError``.
        """
        _runtime_role_spec(role)
        return cast(ScopedKey, getattr(self, role))

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        env_file: str | Path | None = None,
    ) -> Self:
        """Load runtime settings through ``resolve_environ``.

        ``environ`` wins over ``env_file``, which fills its gaps; otherwise
        ``os.environ`` wins over the resolved env-file hierarchy. Blank
        ``LAKEHOUSE_*`` values always fall back to the portability defaults.
        Inside sbx, implicit loading also supplies deterministic dummy
        credentials for the scoped keys.
        """
        env = resolve_environ(
            environ,
            env_file=env_file,
            sandbox_defaults=SANDBOX_DEFAULTS,
        )
        return cls(
            s3_endpoint=_env_value(env, ENV_S3_ENDPOINT, S3_ENDPOINT),
            s3_region=_env_value(env, ENV_S3_REGION, S3_REGION),
            catalog=CatalogSettings(
                uri=_env_value(env, ENV_CATALOG_URI, CATALOG_URI),
                warehouse=cast(
                    Literal["warehouse"],
                    _env_value(env, ENV_CATALOG_WAREHOUSE, BUCKET_WAREHOUSE),
                ),
            ),
            landing_rw=_load_scoped_key(env, "landing_rw"),
            warehouse_rw=_load_scoped_key(env, "warehouse_rw"),
            serving_rw=_load_scoped_key(env, "serving_rw"),
        )


SANDBOX_DEFAULTS: Final = {name: sandbox_dummy_value(name) for name in RUNTIME_KEY_ENV_NAMES}


def _env_value(env: Mapping[str, str], name: str, default: str) -> str:
    value = env.get(name, "").strip()
    return value or default


def _load_scoped_key(env: Mapping[str, str], role: S3Role) -> ScopedKey:
    spec = RUNTIME_ROLES[role]
    return ScopedKey(
        access_key_id=env.get(spec.access_key_env, "").strip(),
        secret_access_key=env.get(spec.secret_access_key_env, "").strip(),
    )
