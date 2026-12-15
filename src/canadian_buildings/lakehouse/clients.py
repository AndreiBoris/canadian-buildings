"""Reusable runtime clients for the local lakehouse stack.

Every factory resolves ``LakehouseSettings`` from the authoritative environment
when no explicit settings object is supplied. Client-construction failures are
re-raised as sanitized ``LakehouseClientError`` instances so credentials can
never reach logs, tracebacks, or test output.
"""

from __future__ import annotations

import contextlib
from typing import Final, Literal
from urllib.parse import urlparse

import boto3
import duckdb
from botocore.client import BaseClient
from botocore.config import Config
from pyiceberg.catalog.rest import RestCatalog

from .settings import LakehouseSettings, ScopedKey

S3Role = Literal["landing_rw", "warehouse_rw", "serving_rw"]
S3_ROLES: Final = ("landing_rw", "warehouse_rw", "serving_rw")
DUCKDB_CATALOG_ALIAS: Final = "lakekeeper"
DUCKDB_SECRET_NAME: Final = "canadian_buildings_warehouse"
DUCKDB_BOOTSTRAP_STATEMENTS: Final = (
    "INSTALL httpfs",
    "LOAD httpfs",
    "INSTALL iceberg",
    "LOAD iceberg",
)


class LakehouseClientError(RuntimeError):
    """A sanitized client-construction failure safe to print."""


def _resolve_settings(settings: LakehouseSettings | None) -> LakehouseSettings:
    return settings if settings is not None else LakehouseSettings.from_env()


def _scoped_key(role: S3Role, settings: LakehouseSettings) -> ScopedKey:
    if role == "landing_rw":
        return settings.landing_rw
    if role == "warehouse_rw":
        return settings.warehouse_rw
    if role == "serving_rw":
        return settings.serving_rw
    raise ValueError(f"unknown S3 role {role!r}; expected one of {S3_ROLES}")


def _redact(message: str, settings: LakehouseSettings) -> str:
    """Replace raw and SQL-escaped credentials in a diagnostic message."""
    candidates: set[str] = set()
    for key in (settings.landing_rw, settings.warehouse_rw, settings.serving_rw):
        for value in (key.access_key_id, key.secret_access_key.get_secret_value()):
            if not value:
                continue
            candidates.add(value)
            candidates.add(value.replace("'", "''"))
    # Longest first so an escaped value cannot be partially replaced first and
    # leave a stray quote from the original literal.
    for value in sorted(candidates, key=len, reverse=True):
        message = message.replace(value, "***")
    return message


def _client_error(
    context: str,
    exc: Exception,
    settings: LakehouseSettings,
) -> LakehouseClientError:
    detail = _redact(str(exc), settings).strip()
    message = f"{context}: {type(exc).__name__}"
    if detail:
        message = f"{message}: {detail}"
    return LakehouseClientError(message)


def get_s3_client(
    role: S3Role,
    settings: LakehouseSettings | None = None,
) -> BaseClient:
    """Return a path-style boto3 S3 client for one bucket-scoped runtime key.

    ``role`` is validated at runtime so a bad string cannot fall through to a
    default credential. Unknown roles raise ``ValueError``; client-construction
    failures raise a secret-free ``LakehouseClientError``.
    """
    if role not in S3_ROLES:
        raise ValueError(f"unknown S3 role {role!r}; expected one of {S3_ROLES}")
    resolved = _resolve_settings(settings)
    key = _scoped_key(role, resolved)
    try:
        return boto3.client(
            "s3",
            endpoint_url=resolved.s3_endpoint,
            region_name=resolved.s3_region,
            aws_access_key_id=key.access_key_id,
            aws_secret_access_key=key.secret_access_key.get_secret_value(),
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )
    except Exception as exc:
        raise _client_error("failed to create S3 client", exc, resolved) from None


def _iceberg_catalog_properties(settings: LakehouseSettings) -> dict[str, str]:
    return {
        "uri": settings.catalog.uri,
        "warehouse": settings.catalog.warehouse,
        "s3.endpoint": settings.s3_endpoint,
        "s3.region": settings.s3_region,
        "s3.access-key-id": settings.warehouse_rw.access_key_id,
        "s3.secret-access-key": settings.warehouse_rw.secret_access_key.get_secret_value(),
        "s3.path-style-access": "true",
        # PyIceberg 0.12 reads force-virtual-addressing, not path-style-access.
        "s3.force-virtual-addressing": "false",
        # The configured region is authoritative; never ask AWS to resolve it.
        "s3.resolve-region": "false",
    }


def get_iceberg_catalog(settings: LakehouseSettings | None = None) -> RestCatalog:
    """Return a PyIceberg REST catalog using the static ``warehouse_rw`` key.

    Settings resolve from ``LakehouseSettings.from_env()`` when omitted. The
    catalog fetch is wrapped so a failed connection cannot echo credentials.
    """
    resolved = _resolve_settings(settings)
    try:
        return RestCatalog(
            resolved.catalog.warehouse,
            **_iceberg_catalog_properties(resolved),
        )
    except Exception as exc:
        raise _client_error("failed to create Iceberg catalog", exc, resolved) from None


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _duckdb_endpoint(settings: LakehouseSettings) -> str:
    parsed = urlparse(settings.s3_endpoint)
    if parsed.hostname is None or parsed.port is None:
        raise ValueError("s3_endpoint must include a host and port")
    return f"{parsed.hostname}:{parsed.port}"


def _duckdb_s3_secret_sql(settings: LakehouseSettings) -> str:
    endpoint = _duckdb_endpoint(settings)
    scope = f"s3://{settings.buckets.warehouse}/"
    return (
        f"CREATE OR REPLACE SECRET {DUCKDB_SECRET_NAME} ("
        "TYPE s3, PROVIDER config, "
        f"KEY_ID {_sql_literal(settings.warehouse_rw.access_key_id)}, "
        f"SECRET {_sql_literal(settings.warehouse_rw.secret_access_key.get_secret_value())}, "
        f"ENDPOINT {_sql_literal(endpoint)}, "
        f"REGION {_sql_literal(settings.s3_region)}, "
        "USE_SSL false, URL_STYLE 'path', "
        f"SCOPE {_sql_literal(scope)}"
        ")"
    )


def _duckdb_attach_sql(settings: LakehouseSettings) -> str:
    return (
        f"ATTACH {_sql_literal(settings.catalog.warehouse)} "
        f"AS {DUCKDB_CATALOG_ALIAS} ("
        "TYPE iceberg, "
        f"URI {_sql_literal(settings.catalog.uri)}, "
        "AUTHORIZATION_TYPE 'none', "
        "ACCESS_DELEGATION_MODE 'none'"
        ")"
    )


def get_duckdb_connection(
    settings: LakehouseSettings | None = None,
    *,
    database: str = ":memory:",
    read_only: bool = False,
    connection: duckdb.DuckDBPyConnection | None = None,
) -> duckdb.DuckDBPyConnection:
    """Return a DuckDB connection with the warehouse S3 secret and catalog.

    The S3 secret uses ``PROVIDER config``, a scheme-less ``host:port``
    endpoint, path-style URLs, and a trailing-slash warehouse scope. The
    Lakekeeper catalog is attached with static access delegation so DuckDB uses
    that same secret for data files.

    Passing ``connection`` is for callers (and offline tests) that already own a
    connection; ``database`` and ``read_only`` must stay at their defaults then.
    """
    if connection is not None and (database != ":memory:" or read_only):
        raise ValueError("database and read_only cannot be set when connection is provided")
    if connection is None and database == ":memory:" and read_only:
        raise ValueError("read_only is not supported for an in-memory DuckDB connection")

    resolved = _resolve_settings(settings)
    owned = connection is None
    try:
        con = (
            connection
            if connection is not None
            else duckdb.connect(
                database,
                read_only=read_only,
            )
        )
    except Exception as exc:
        raise _client_error("failed to open DuckDB connection", exc, resolved) from None

    try:
        for statement in DUCKDB_BOOTSTRAP_STATEMENTS:
            con.execute(statement)
        con.execute(_duckdb_s3_secret_sql(resolved))
        con.execute(_duckdb_attach_sql(resolved))
        return con
    except Exception as exc:
        if owned:
            # Closing a broken connection must not replace the sanitized error.
            with contextlib.suppress(Exception):
                con.close()
        raise _client_error(
            "failed to configure DuckDB lakehouse connection",
            exc,
            resolved,
        ) from None
