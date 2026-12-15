"""Offline tests for the runtime lakehouse client factories.

The DuckDB tests use a recording connection and the PyIceberg tests patch the
catalog constructor, so ``make verify`` never downloads extensions or contacts a
live catalog.
"""

from __future__ import annotations

import logging
import secrets
from typing import Any, cast

import duckdb
import pytest

import canadian_buildings.lakehouse as lakehouse
from canadian_buildings import env_file
from canadian_buildings.lakehouse import clients
from canadian_buildings.lakehouse.clients import (
    DUCKDB_BOOTSTRAP_STATEMENTS,
    LakehouseClientError,
    get_duckdb_connection,
    get_iceberg_catalog,
    get_s3_client,
)
from canadian_buildings.lakehouse.settings import (
    ENV_LANDING_RW_ACCESS_KEY_ID,
    ENV_LANDING_RW_SECRET_ACCESS_KEY,
    ENV_SERVING_RW_ACCESS_KEY_ID,
    ENV_SERVING_RW_SECRET_ACCESS_KEY,
    ENV_WAREHOUSE_RW_ACCESS_KEY_ID,
    ENV_WAREHOUSE_RW_SECRET_ACCESS_KEY,
    RUNTIME_ROLES,
    LakehouseSettings,
    S3Role,
    ScopedKey,
)

ACCESS_KEY_PREFIX = "GK"


def _env() -> dict[str, str]:
    return {
        ENV_LANDING_RW_ACCESS_KEY_ID: ACCESS_KEY_PREFIX + "0" * 24,
        ENV_LANDING_RW_SECRET_ACCESS_KEY: "landing-secret-value",
        ENV_WAREHOUSE_RW_ACCESS_KEY_ID: ACCESS_KEY_PREFIX + "1" * 24,
        ENV_WAREHOUSE_RW_SECRET_ACCESS_KEY: "warehouse-secret-value",
        ENV_SERVING_RW_ACCESS_KEY_ID: ACCESS_KEY_PREFIX + "2" * 24,
        ENV_SERVING_RW_SECRET_ACCESS_KEY: "serving-secret-value",
    }


@pytest.fixture
def settings() -> LakehouseSettings:
    return LakehouseSettings.from_env(environ=_env())


def _credentials(settings: LakehouseSettings) -> list[str]:
    keys = [settings.scoped_key(role) for role in RUNTIME_ROLES]
    return [
        value
        for key in keys
        for value in (key.access_key_id, key.secret_access_key.get_secret_value())
        if value
    ]


def _assert_secret_free(message: str, settings: LakehouseSettings) -> None:
    assert all(value not in message for value in _credentials(settings))


class RecordingConnection:
    """Minimal DuckDB connection double that records the SQL it receives."""

    def __init__(self, error: Exception | None = None) -> None:
        self.queries: list[str] = []
        self.closed = False
        self._error = error

    def execute(self, query: str) -> RecordingConnection:
        self.queries.append(query)
        if self._error is not None:
            raise self._error
        return self

    def close(self) -> None:
        self.closed = True

    def __repr__(self) -> str:
        return "RecordingConnection()"


class FakeRestCatalog:
    def __init__(self, name: str, **properties: str) -> None:
        self.name = name
        self.properties = properties


class RaisingRestCatalog:
    def __init__(self, name: str, **properties: str) -> None:
        raise RuntimeError(f"catalog rejected {properties['s3.secret-access-key']}")


def _recording() -> RecordingConnection:
    return RecordingConnection()


def _as_connection(recorder: RecordingConnection) -> duckdb.DuckDBPyConnection:
    return cast(duckdb.DuckDBPyConnection, recorder)


def test_get_s3_client_configures_path_style_and_checksums(
    settings: LakehouseSettings,
) -> None:
    client = get_s3_client("warehouse_rw", settings)
    config = cast(Any, client.meta.config)
    try:
        assert client.meta.endpoint_url == settings.s3_endpoint
        assert client.meta.region_name == settings.s3_region
        assert config.signature_version == "s3v4"
        assert config.s3 == {"addressing_style": "path"}
        assert config.request_checksum_calculation == "when_required"
        assert config.response_checksum_validation == "when_required"
    finally:
        client.close()


def test_get_s3_client_selects_the_scoped_key(
    settings: LakehouseSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    def fake_client(service_name: str, **kwargs: Any) -> object:
        calls.append({"service_name": service_name, **kwargs})
        return object()

    monkeypatch.setattr(clients.boto3, "client", fake_client)

    expected = {
        "landing_rw": settings.landing_rw,
        "warehouse_rw": settings.warehouse_rw,
        "serving_rw": settings.serving_rw,
    }
    for role, key in expected.items():
        get_s3_client(cast(S3Role, role), settings)
        call = calls[-1]
        assert call["service_name"] == "s3"
        assert call["endpoint_url"] == settings.s3_endpoint
        assert call["region_name"] == settings.s3_region
        assert call["aws_access_key_id"] == key.access_key_id
        assert secrets.compare_digest(
            call["aws_secret_access_key"],
            key.secret_access_key.get_secret_value(),
        )
        assert call["config"].signature_version == "s3v4"
        assert call["config"].s3 == {"addressing_style": "path"}


def test_get_s3_client_rejects_unknown_roles(settings: LakehouseSettings) -> None:
    with pytest.raises(ValueError, match="unknown S3 role") as exc_info:
        get_s3_client(cast(S3Role, "admin"), settings)

    _assert_secret_free(str(exc_info.value), settings)


def test_get_s3_client_rejects_unknown_roles_before_loading_settings() -> None:
    with pytest.raises(ValueError, match="unknown S3 role"):
        get_s3_client(cast(S3Role, "admin"))


def test_get_s3_client_sanitizes_construction_errors(
    settings: LakehouseSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()

    def fake_client(*args: Any, **kwargs: Any) -> object:
        raise RuntimeError(f"boto rejected {secret}")

    monkeypatch.setattr(clients.boto3, "client", fake_client)

    with pytest.raises(LakehouseClientError) as exc_info:
        get_s3_client("warehouse_rw", settings)

    message = str(exc_info.value)
    _assert_secret_free(message, settings)
    assert "***" in message
    assert exc_info.value.__cause__ is None


def test_get_iceberg_catalog_wires_static_warehouse_key(
    settings: LakehouseSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(clients, "RestCatalog", FakeRestCatalog)

    catalog = get_iceberg_catalog(settings)

    assert catalog.name == "warehouse"
    properties = catalog.properties
    assert properties["uri"] == settings.catalog.uri
    assert properties["warehouse"] == settings.catalog.warehouse
    assert properties["s3.endpoint"] == settings.s3_endpoint
    assert properties["s3.region"] == settings.s3_region
    assert properties["s3.access-key-id"] == settings.warehouse_rw.access_key_id
    assert secrets.compare_digest(
        properties["s3.secret-access-key"],
        settings.warehouse_rw.secret_access_key.get_secret_value(),
    )
    assert properties["s3.path-style-access"] == "true"
    assert properties["s3.force-virtual-addressing"] == "false"
    assert properties["s3.resolve-region"] == "false"
    assert all(
        value not in properties.values()
        for value in (
            settings.landing_rw.access_key_id,
            settings.landing_rw.secret_access_key.get_secret_value(),
            settings.serving_rw.access_key_id,
            settings.serving_rw.secret_access_key.get_secret_value(),
        )
    )


def test_get_iceberg_catalog_sanitizes_construction_errors(
    settings: LakehouseSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(clients, "RestCatalog", RaisingRestCatalog)

    with pytest.raises(LakehouseClientError) as exc_info:
        get_iceberg_catalog(settings)

    message = str(exc_info.value)
    _assert_secret_free(message, settings)
    assert "***" in message
    assert exc_info.value.__cause__ is None


def test_get_duckdb_connection_wires_secret_and_attach(
    settings: LakehouseSettings,
) -> None:
    recorder = _recording()
    connection = get_duckdb_connection(settings, connection=_as_connection(recorder))

    assert connection is _as_connection(recorder)
    assert recorder.closed is False
    assert recorder.queries[:4] == list(DUCKDB_BOOTSTRAP_STATEMENTS)
    assert len(recorder.queries) == 6

    secret_sql = recorder.queries[4]
    attach_sql = recorder.queries[5]
    warehouse_secret = settings.warehouse_rw.secret_access_key.get_secret_value()
    assert secret_sql.count(warehouse_secret) == 1
    assert "CREATE OR REPLACE SECRET canadian_buildings_warehouse" in secret_sql
    assert "TYPE s3, PROVIDER config" in secret_sql
    assert f"KEY_ID '{settings.warehouse_rw.access_key_id}'" in secret_sql
    assert "ENDPOINT 's3.local:3900'" in secret_sql
    assert "REGION 'garage'" in secret_sql
    assert "USE_SSL false" in secret_sql
    assert "URL_STYLE 'path'" in secret_sql
    assert "SCOPE 's3://warehouse/'" in secret_sql
    assert "PERSISTENT" not in secret_sql

    assert "ATTACH 'warehouse' AS lakekeeper" in attach_sql
    assert "TYPE iceberg" in attach_sql
    assert "URI 'http://127.0.0.1:8181/catalog'" in attach_sql
    assert "AUTHORIZATION_TYPE 'none'" in attach_sql
    assert "ACCESS_DELEGATION_MODE 'none'" in attach_sql

    combined_sql = secret_sql + "\n" + attach_sql
    assert all(
        value not in combined_sql
        for value in (
            settings.landing_rw.access_key_id,
            settings.landing_rw.secret_access_key.get_secret_value(),
            settings.serving_rw.access_key_id,
            settings.serving_rw.secret_access_key.get_secret_value(),
        )
    )


def test_get_duckdb_connection_escapes_sql_literals() -> None:
    key = ScopedKey(access_key_id="GK'quoted", secret_access_key="sec'ret")
    settings = LakehouseSettings(landing_rw=key, warehouse_rw=key, serving_rw=key)
    recorder = _recording()

    get_duckdb_connection(settings, connection=_as_connection(recorder))

    secret_sql = recorder.queries[4]
    assert "KEY_ID 'GK''quoted'" in secret_sql
    assert "SECRET 'sec''ret'" in secret_sql


def test_get_duckdb_connection_sanitizes_errors(
    settings: LakehouseSettings,
) -> None:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()
    access_key = settings.warehouse_rw.access_key_id
    recorder = RecordingConnection(RuntimeError(f"failed for {access_key} {secret}"))

    with pytest.raises(LakehouseClientError) as exc_info:
        get_duckdb_connection(settings, connection=_as_connection(recorder))

    message = str(exc_info.value)
    _assert_secret_free(message, settings)
    assert "***" in message
    assert recorder.closed is False
    assert exc_info.value.__cause__ is None


def test_get_duckdb_connection_redacts_escaped_secret() -> None:
    key = ScopedKey(access_key_id="GK'quoted", secret_access_key="sec'ret")
    quoted = LakehouseSettings(landing_rw=key, warehouse_rw=key, serving_rw=key)
    recorder = RecordingConnection(RuntimeError("failed for sec''ret"))

    with pytest.raises(LakehouseClientError) as exc_info:
        get_duckdb_connection(quoted, connection=_as_connection(recorder))

    assert "sec'ret" not in str(exc_info.value)
    assert "sec''ret" not in str(exc_info.value)
    assert "***" in str(exc_info.value)


def test_get_duckdb_connection_closes_owned_connection_on_error(
    settings: LakehouseSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = RecordingConnection(RuntimeError("extension failed"))
    monkeypatch.setattr(clients.duckdb, "connect", lambda *args, **kwargs: recorder)

    with pytest.raises(LakehouseClientError):
        get_duckdb_connection(settings)

    assert recorder.closed is True


def test_get_duckdb_connection_rejects_conflicting_options(
    settings: LakehouseSettings,
) -> None:
    recorder = _recording()

    with pytest.raises(ValueError, match="database and read_only"):
        get_duckdb_connection(
            settings,
            connection=_as_connection(recorder),
            database="warehouse.duckdb",
        )
    with pytest.raises(ValueError, match="database and read_only"):
        get_duckdb_connection(
            settings,
            connection=_as_connection(recorder),
            read_only=True,
        )
    with pytest.raises(ValueError, match="read_only is not supported"):
        get_duckdb_connection(settings, database=":memory:", read_only=True)


def test_factories_use_default_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(env_file.ENV_FILE_ENV, raising=False)
    monkeypatch.setattr(env_file, "is_sandbox", lambda: True)
    monkeypatch.setattr(clients, "RestCatalog", FakeRestCatalog)

    client = get_s3_client("landing_rw")
    try:
        assert client.meta.endpoint_url == "http://s3.local:3900"
        assert client.meta.region_name == "garage"
    finally:
        client.close()

    catalog = get_iceberg_catalog()
    assert catalog.properties["uri"] == "http://127.0.0.1:8181/catalog"

    recorder = RecordingConnection()
    get_duckdb_connection(connection=_as_connection(recorder))
    assert "SCOPE 's3://warehouse/'" in recorder.queries[4]


def test_factories_do_not_log_credentials(
    settings: LakehouseSettings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(clients.boto3, "client", lambda *args, **kwargs: object())
    monkeypatch.setattr(clients, "RestCatalog", FakeRestCatalog)
    recorder = _recording()

    get_s3_client("landing_rw", settings)
    get_iceberg_catalog(settings)
    get_duckdb_connection(settings, connection=_as_connection(recorder))

    assert all(value not in caplog.text for value in _credentials(settings))


def test_lakehouse_package_reexports_factories() -> None:
    assert lakehouse.get_s3_client is get_s3_client
    assert lakehouse.get_iceberg_catalog is get_iceberg_catalog
    assert lakehouse.get_duckdb_connection is get_duckdb_connection
    assert lakehouse.LakehouseClientError is LakehouseClientError
    assert "get_s3_client" in lakehouse.__all__
    assert "LakehouseClientError" in lakehouse.__all__


def test_lakehouse_package_reexports_runtime_roles() -> None:
    assert clients.S3Role is S3Role
    assert clients.RUNTIME_ROLES is RUNTIME_ROLES
    assert lakehouse.S3Role is S3Role
    assert lakehouse.RUNTIME_ROLES is RUNTIME_ROLES
    assert "S3Role" in lakehouse.__all__
    assert "RUNTIME_ROLES" in lakehouse.__all__
