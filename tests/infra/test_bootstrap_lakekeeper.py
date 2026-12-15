"""Offline tests for the Lakekeeper bootstrap and warehouse registration."""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any, Final, cast

import httpx
import pytest

from infra import bootstrap_lakekeeper
from infra.bootstrap_lakekeeper import (
    BootstrapConfig,
    BootstrapError,
    BootstrapReport,
    LakekeeperClient,
    LakekeeperUnavailable,
    load_config,
    run_bootstrap,
)

MANAGEMENT_URL: Final = "http://127.0.0.1:8181"
DEFAULT_PROJECT_ID: Final = "00000000-0000-0000-0000-000000000000"


@pytest.fixture
def env_values() -> dict[str, str]:
    return {
        "LAKEHOUSE_S3_ENDPOINT": "http://s3.local:3900",
        "LAKEHOUSE_S3_REGION": "garage",
        "LAKEHOUSE_CATALOG_URI": "http://127.0.0.1:8181/catalog",
        "LAKEHOUSE_CATALOG_WAREHOUSE": "warehouse",
        "LANDING_RW_ACCESS_KEY_ID": f"GK{secrets.token_hex(12)}",
        "LANDING_RW_SECRET_ACCESS_KEY": secrets.token_hex(32),
        "WAREHOUSE_RW_ACCESS_KEY_ID": f"GK{secrets.token_hex(12)}",
        "WAREHOUSE_RW_SECRET_ACCESS_KEY": secrets.token_hex(32),
        "SERVING_RW_ACCESS_KEY_ID": f"GK{secrets.token_hex(12)}",
        "SERVING_RW_SECRET_ACCESS_KEY": secrets.token_hex(32),
    }


def _write_env(tmp_path: Path, values: dict[str, str]) -> Path:
    path = tmp_path / "infra.env"
    path.write_text(
        "\n".join(f"{key}={value}" for key, value in values.items()) + "\n",
        encoding="utf-8",
    )
    return path


@pytest.fixture
def config(tmp_path: Path, env_values: dict[str, str]) -> BootstrapConfig:
    return load_config(
        env_file=_write_env(tmp_path, env_values),
        lakekeeper_url=None,
    )


def _profile(**overrides: Any) -> dict[str, Any]:
    profile: dict[str, Any] = {
        "type": "s3",
        "flavor": "s3-compat",
        "bucket": "warehouse",
        "region": "garage",
        "endpoint": "http://s3.local:3900",
        "path-style-access": True,
        "sts-enabled": False,
        "remote-signing-enabled": False,
    }
    profile.update(overrides)
    return profile


def _credential(config: BootstrapConfig) -> dict[str, str]:
    return {
        "type": "s3",
        "credential-type": "access-key",
        "aws-access-key-id": config.lakehouse.warehouse_rw.access_key_id,
        "aws-secret-access-key": config.lakehouse.warehouse_rw.secret_access_key.get_secret_value(),
    }


class FakeLakekeeper:
    """Stateful Lakekeeper Management API v1 fake using v0.15.2 wire names."""

    def __init__(self) -> None:
        self.bootstrapped = False
        self.default_project_id: str | None = DEFAULT_PROJECT_ID
        self.pre_bootstrap_project_id: str | None = DEFAULT_PROJECT_ID
        self.warehouses: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str]] = []
        self.info_calls = 0
        self.info_failures = 0
        self.bootstrap_status = 204
        self.ignore_bootstrap = False
        self.create_status = 201
        self.storage_status = 200
        self.credential_status = 200
        self.ignore_storage_update = False
        self.fail_storage = False
        self.fail_credential_message: str | None = None
        self.corrupt_created_storage_type: str | None = None
        self.corrupt_created_delete_type: str | None = None
        self.bootstrap_calls = 0
        self.create_calls = 0
        self.storage_calls = 0
        self.credential_calls = 0
        self.bootstrap_payloads: list[dict[str, Any]] = []
        self.list_requests: list[dict[str, Any]] = []
        self.create_payloads: list[dict[str, Any]] = []
        self.create_headers: list[dict[str, str]] = []
        self.storage_payloads: list[dict[str, Any]] = []
        self.credential_payloads: list[dict[str, Any]] = []
        self._counter = 0

    @staticmethod
    def _ok(payload: Any = None, *, status: int = 200) -> httpx.Response:
        if status == 204:
            return httpx.Response(204)
        return httpx.Response(status, json=payload)

    @staticmethod
    def _error(status: int, error_type: str, message: str) -> httpx.Response:
        return httpx.Response(
            status,
            json={
                "error": {
                    "message": message,
                    "type": error_type,
                    "code": status,
                    "stack": [],
                }
            },
        )

    @staticmethod
    def _body(request: httpx.Request) -> dict[str, Any]:
        if not request.content:
            return {}
        return cast(dict[str, Any], json.loads(request.content))

    def seed_warehouse(
        self,
        *,
        name: str = "warehouse",
        status: str = "active",
        profile: dict[str, Any] | None = None,
        delete_profile: dict[str, Any] | None = None,
    ) -> str:
        self._counter += 1
        warehouse_id = f"00000000-0000-0000-0000-{self._counter:012d}"
        self.warehouses[warehouse_id] = {
            "warehouse-id": warehouse_id,
            "id": warehouse_id,
            "name": name,
            "project-id": self.default_project_id,
            "status": status,
            "storage-profile": profile or _profile(),
            "delete-profile": delete_profile or {"type": "hard"},
            "storage-credential-type": {
                "type": "s3",
                "credential-type": "access-key",
            },
        }
        return warehouse_id

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        self.calls.append((method, path))

        if method == "GET" and path == "/management/v1/info":
            self.info_calls += 1
            if self.info_failures:
                self.info_failures -= 1
                raise httpx.ConnectError("not ready")
            return self._ok(
                {
                    "version": "0.15.2",
                    "lakekeeper-version": "0.15.2",
                    "bootstrapped": self.bootstrapped,
                    "server-id": None,
                    "default-project-id": (
                        self.default_project_id
                        if self.bootstrapped
                        else self.pre_bootstrap_project_id
                    ),
                    "authz-backend": "allow-all",
                    "aws-system-identities-enabled": False,
                    "azure-system-identities-enabled": False,
                    "gcp-system-identities-enabled": False,
                    "queues": [],
                    "managed-role-providers": [],
                }
            )
        if method == "POST" and path == "/management/v1/bootstrap":
            body = self._body(request)
            self.bootstrap_payloads.append(body)
            self.bootstrap_calls += 1
            if self.bootstrapped:
                return self._error(
                    400,
                    "CatalogAlreadyBootstrapped",
                    "Catalog is not open for bootstrap",
                )
            if body != {"accept-terms-of-use": True}:
                return self._error(400, "TermsOfUseNotAccepted", "terms not accepted")
            if not self.ignore_bootstrap:
                self.bootstrapped = True
            return self._ok(status=self.bootstrap_status)
        if method == "GET" and path == "/management/v1/warehouse":
            statuses = request.url.params.get_list("warehouseStatus")
            self.list_requests.append({"statuses": statuses, "headers": dict(request.headers)})
            warehouses = [
                warehouse
                for warehouse in self.warehouses.values()
                if not statuses or warehouse["status"] in statuses
            ]
            return self._ok({"warehouses": warehouses})
        if method == "POST" and path == "/management/v1/warehouse":
            body = self._body(request)
            self.create_payloads.append(body)
            self.create_headers.append(dict(request.headers))
            self.create_calls += 1
            self._counter += 1
            warehouse_id = f"00000000-0000-0000-0000-{self._counter:012d}"
            warehouse = {
                "warehouse-id": warehouse_id,
                "id": warehouse_id,
                "name": body["warehouse-name"],
                "project-id": self.default_project_id,
                "status": "active",
                "storage-profile": body["storage-profile"],
                "delete-profile": body["delete-profile"],
                "storage-credential-type": {
                    "type": body["storage-credential"]["type"],
                    "credential-type": body["storage-credential"]["credential-type"],
                },
            }
            if self.corrupt_created_storage_type is not None:
                warehouse["storage-profile"] = {
                    **warehouse["storage-profile"],
                    "type": self.corrupt_created_storage_type,
                }
            if self.corrupt_created_delete_type is not None:
                warehouse["delete-profile"] = {"type": self.corrupt_created_delete_type}
            self.warehouses[warehouse_id] = warehouse
            return self._ok(warehouse, status=self.create_status)

        prefix = "/management/v1/warehouse/"
        if method == "POST" and path.startswith(prefix) and path.endswith("/storage"):
            warehouse_id = path[len(prefix) : -len("/storage")]
            body = self._body(request)
            self.storage_payloads.append(body)
            self.storage_calls += 1
            warehouse = self.warehouses.get(warehouse_id)
            if warehouse is None:
                return self._error(404, "WarehouseNotFound", "warehouse not found")
            if self.fail_storage:
                return self._error(
                    400,
                    "StorageValidationFailed",
                    "storage validation failed",
                )
            if not self.ignore_storage_update:
                warehouse["storage-profile"] = body["storage-profile"]
            return self._ok(warehouse, status=self.storage_status)
        if method == "POST" and path.startswith(prefix) and path.endswith("/storage-credential"):
            warehouse_id = path[len(prefix) : -len("/storage-credential")]
            body = self._body(request)
            self.credential_payloads.append(body)
            self.credential_calls += 1
            warehouse = self.warehouses.get(warehouse_id)
            if warehouse is None:
                return self._error(404, "WarehouseNotFound", "warehouse not found")
            if self.fail_credential_message is not None:
                return self._error(
                    400,
                    "StorageValidationFailed",
                    self.fail_credential_message,
                )
            credential = body["new-storage-credential"]
            warehouse["storage-credential-type"] = {
                "type": credential["type"],
                "credential-type": credential["credential-type"],
            }
            return self._ok(warehouse, status=self.credential_status)

        return self._error(404, "NotFound", f"unknown endpoint {method} {path}")


@pytest.fixture
def fake() -> FakeLakekeeper:
    return FakeLakekeeper()


def _run(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
    *,
    sync_credential: bool = False,
    attempts: int = bootstrap_lakekeeper.READINESS_ATTEMPTS,
) -> BootstrapReport:
    client = LakekeeperClient(
        config.management_url,
        transport=httpx.MockTransport(fake.handle),
    )
    try:
        return run_bootstrap(
            config,
            client=client,
            sleep=lambda _: None,
            attempts=attempts,
            sync_credential=sync_credential,
        )
    finally:
        client.close()


def _mutation_counters(fake: FakeLakekeeper) -> dict[str, int]:
    return {
        "bootstrap": fake.bootstrap_calls,
        "create": fake.create_calls,
        "storage": fake.storage_calls,
        "credential": fake.credential_calls,
    }


def test_first_run_bootstraps_and_creates_warehouse(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    report = _run(fake, config)

    assert report.bootstrap_applied is True
    assert report.warehouse_created is True
    assert report.storage_updated is False
    assert report.credential_synced is False
    assert report.mutations == 2
    assert fake.bootstrap_payloads == [{"accept-terms-of-use": True}]
    assert fake.create_calls == 1
    payload = fake.create_payloads[0]
    assert payload["warehouse-name"] == "warehouse"
    assert payload["storage-profile"] == _profile()
    assert "key-prefix" not in payload["storage-profile"]
    assert payload["delete-profile"] == {"type": "hard"}
    assert payload["storage-credential"] == _credential(config)
    assert "project-id" not in payload
    assert fake.create_headers[0]["x-project-id"] == DEFAULT_PROJECT_ID
    assert fake.list_requests[0]["headers"]["x-project-id"] == DEFAULT_PROJECT_ID
    assert set(fake.list_requests[0]["statuses"]) == {"active", "inactive"}


def test_uses_post_bootstrap_project_id(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    fake.pre_bootstrap_project_id = None
    fake.default_project_id = "00000000-0000-0000-0000-000000000099"

    report = _run(fake, config)

    assert report.bootstrap_applied is True
    assert fake.create_headers[0]["x-project-id"] == fake.default_project_id
    assert fake.list_requests[0]["headers"]["x-project-id"] == fake.default_project_id


def test_requires_default_project_id(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    fake.bootstrapped = True
    fake.default_project_id = None

    with pytest.raises(BootstrapError, match="default-project-id"):
        _run(fake, config)

    assert fake.create_calls == 0


def test_second_run_is_zero_mutation(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    _run(fake, config)
    before = _mutation_counters(fake)

    report = _run(fake, config)

    assert report.bootstrap_applied is False
    assert report.warehouse_created is False
    assert report.storage_updated is False
    assert report.credential_synced is False
    assert report.mutations == 0
    assert _mutation_counters(fake) == before
    assert fake.storage_payloads == []
    assert fake.credential_payloads == []


def test_already_bootstrapped_matching_warehouse_is_noop(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    fake.bootstrapped = True
    fake.seed_warehouse()

    report = _run(fake, config)

    assert report.mutations == 0
    assert fake.bootstrap_calls == 0
    assert fake.create_calls == 0
    assert fake.storage_calls == 0
    assert fake.credential_calls == 0


def test_mutable_profile_drift_updates_storage(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    fake.bootstrapped = True
    fake.seed_warehouse(
        profile=_profile(
            endpoint="http://127.0.0.1:3900",
            flavor="aws",
            **{
                "path-style-access": False,
                "sts-enabled": True,
                "remote-signing-enabled": True,
            },
        )
    )

    report = _run(fake, config)

    assert report.storage_updated is True
    assert report.credential_synced is False
    assert report.mutations == 1
    assert fake.storage_calls == 1
    assert fake.storage_payloads[0]["storage-profile"] == _profile()
    assert fake.storage_payloads[0]["storage-credential"] == _credential(config)
    assert "delete-profile" not in fake.storage_payloads[0]
    assert next(iter(fake.warehouses.values()))["storage-profile"] == _profile()


def test_trailing_slash_and_extra_defaults_are_noop(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    fake.bootstrapped = True
    fake.seed_warehouse(
        profile=_profile(
            endpoint="http://s3.local:3900/",
            **{
                "push-s3-delete-disabled": True,
                "sts-token-validity-seconds": 3600,
                "sts-session-tags": {},
                "remote-signing-url-style": "auto",
            },
        )
    )

    report = _run(fake, config)

    assert report.mutations == 0
    assert fake.storage_calls == 0


def test_omitted_remote_signing_is_treated_as_true(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    fake.bootstrapped = True
    profile = _profile()
    profile.pop("remote-signing-enabled")
    fake.seed_warehouse(profile=profile)

    report = _run(fake, config)

    assert report.storage_updated is True
    assert fake.storage_payloads[0]["storage-profile"]["remote-signing-enabled"] is False


@pytest.mark.parametrize("key_prefix", [None, ""])
def test_empty_key_prefix_is_noop(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
    key_prefix: str | None,
) -> None:
    fake.bootstrapped = True
    fake.seed_warehouse(profile=_profile(**{"key-prefix": key_prefix}))

    report = _run(fake, config)

    assert report.mutations == 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("bucket", "other", id="bucket"),
        pytest.param("region", "us-east-1", id="region"),
        pytest.param("key-prefix", "prefix", id="key-prefix"),
    ],
)
def test_immutable_drift_fails_closed(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
    field: str,
    value: str,
) -> None:
    fake.bootstrapped = True
    fake.seed_warehouse(profile=_profile(**{field: value}))

    with pytest.raises(BootstrapError, match=field):
        _run(fake, config)

    assert fake.storage_calls == 0
    assert fake.credential_calls == 0


def test_wrong_storage_type_fails_closed(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    fake.bootstrapped = True
    fake.seed_warehouse(profile=_profile(type="azure"))

    with pytest.raises(BootstrapError, match="storage type"):
        _run(fake, config)

    assert fake.storage_calls == 0


def test_soft_delete_profile_fails_closed(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    fake.bootstrapped = True
    fake.seed_warehouse(delete_profile={"type": "soft", "expiration-seconds": 1})

    with pytest.raises(BootstrapError, match="delete profile"):
        _run(fake, config)

    assert fake.storage_calls == 0


def test_inactive_warehouse_fails_closed(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    fake.bootstrapped = True
    fake.seed_warehouse(status="inactive")

    with pytest.raises(BootstrapError, match="inactive"):
        _run(fake, config)

    assert fake.storage_calls == 0
    assert fake.credential_calls == 0


@pytest.mark.parametrize("names", [("Warehouse",), ("Warehouse", "warehouse")])
def test_case_insensitive_name_collision_fails_closed(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
    names: tuple[str, ...],
) -> None:
    fake.bootstrapped = True
    for name in names:
        fake.seed_warehouse(name=name)

    with pytest.raises(BootstrapError, match="case-insensitive"):
        _run(fake, config)

    assert fake.storage_calls == 0


def test_sync_credential_updates_current_warehouse(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    fake.bootstrapped = True
    fake.seed_warehouse()

    report = _run(fake, config, sync_credential=True)

    assert report.credential_synced is True
    assert report.storage_updated is False
    assert report.mutations == 1
    assert fake.credential_calls == 1
    assert fake.storage_calls == 0
    assert fake.credential_payloads == [{"new-storage-credential": _credential(config)}]


def test_profile_drift_with_sync_credential_uses_storage_only(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    fake.bootstrapped = True
    fake.seed_warehouse(profile=_profile(endpoint="http://127.0.0.1:3900"))

    report = _run(fake, config, sync_credential=True)

    assert report.storage_updated is True
    assert report.credential_synced is True
    assert report.mutations == 1
    assert fake.storage_calls == 1
    assert fake.credential_calls == 0
    assert fake.storage_payloads[0]["storage-credential"] == _credential(config)


def test_final_verify_rejects_corrupt_storage_type(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    fake.corrupt_created_storage_type = "azure"

    with pytest.raises(BootstrapError, match="storage type"):
        _run(fake, config)


def test_final_verify_rejects_corrupt_delete_profile(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    fake.corrupt_created_delete_type = "soft"

    with pytest.raises(BootstrapError, match="delete profile"):
        _run(fake, config)


def test_final_verify_rejects_mutable_drift(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    fake.bootstrapped = True
    fake.ignore_storage_update = True
    fake.seed_warehouse(profile=_profile(endpoint="http://127.0.0.1:3900"))

    with pytest.raises(BootstrapError, match="mutable drift did not converge"):
        _run(fake, config)


@pytest.mark.parametrize("status", [200, 204])
def test_bootstrap_accepts_success_statuses(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
    status: int,
) -> None:
    fake.bootstrap_status = status

    report = _run(fake, config)

    assert report.bootstrap_applied is True


@pytest.mark.parametrize("status", [200, 201])
def test_create_accepts_success_statuses(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
    status: int,
) -> None:
    fake.create_status = status

    report = _run(fake, config)

    assert report.warehouse_created is True


@pytest.mark.parametrize("status", [200, 204])
def test_storage_accepts_success_statuses(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
    status: int,
) -> None:
    fake.bootstrapped = True
    fake.storage_status = status
    fake.seed_warehouse(profile=_profile(endpoint="http://127.0.0.1:3900"))

    report = _run(fake, config, sync_credential=True)

    assert report.storage_updated is True
    assert report.credential_synced is True
    assert fake.storage_calls == 1
    assert fake.credential_calls == 0


@pytest.mark.parametrize("status", [200, 204])
def test_credential_accepts_success_statuses(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
    status: int,
) -> None:
    fake.bootstrapped = True
    fake.credential_status = status
    fake.seed_warehouse()

    report = _run(fake, config, sync_credential=True)

    assert report.credential_synced is True
    assert report.storage_updated is False
    assert fake.credential_calls == 1
    assert fake.storage_calls == 0


def test_bootstrap_recheck_fails_closed_when_still_unbootstrapped(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    fake.ignore_bootstrap = True

    with pytest.raises(BootstrapError, match="did not report bootstrapped"):
        _run(fake, config)


def test_readiness_retries_until_info_succeeds(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    fake.info_failures = 2

    report = _run(fake, config, attempts=3)

    assert report.bootstrap_applied is True
    assert fake.info_calls >= 3


def test_readiness_timeout_fails_closed(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    fake.info_failures = 99

    with pytest.raises(LakekeeperUnavailable):
        _run(fake, config, attempts=2)

    assert fake.bootstrap_calls == 0


def test_storage_error_points_to_garage_bootstrap(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
) -> None:
    fake.bootstrapped = True
    fake.fail_storage = True
    fake.seed_warehouse(profile=_profile(endpoint="http://127.0.0.1:3900"))

    with pytest.raises(BootstrapError) as exc_info:
        _run(fake, config)

    message = str(exc_info.value)
    assert "make infra-bootstrap-garage" in message
    assert "--sync-credential" not in message


def test_error_message_redacts_secret(
    fake: FakeLakekeeper,
    config: BootstrapConfig,
    env_values: dict[str, str],
) -> None:
    fake.bootstrapped = True
    fake.seed_warehouse()
    secrets_in_message = (
        env_values["WAREHOUSE_RW_SECRET_ACCESS_KEY"],
        env_values["LANDING_RW_SECRET_ACCESS_KEY"],
        env_values["SERVING_RW_SECRET_ACCESS_KEY"],
    )
    fake.fail_credential_message = f"credential rejected for {' '.join(secrets_in_message)}"

    with pytest.raises(BootstrapError) as exc_info:
        _run(fake, config, sync_credential=True)

    message = str(exc_info.value)
    for secret in secrets_in_message:
        assert secret not in message
    assert "***" in message


def test_env_file_wins_over_ambient_exports(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    env_values: dict[str, str],
) -> None:
    monkeypatch.setenv("WAREHOUSE_RW_ACCESS_KEY_ID", f"GK{'9' * 24}")
    monkeypatch.setenv("LAKEHOUSE_CATALOG_URI", "http://localhost:9999/catalog")
    monkeypatch.setenv("LAKEHOUSE_S3_ENDPOINT", "http://127.0.0.1:3900")
    path = _write_env(tmp_path, env_values)

    loaded = load_config(env_file=path, lakekeeper_url=None)

    assert loaded.lakehouse.warehouse_rw.access_key_id == env_values["WAREHOUSE_RW_ACCESS_KEY_ID"]
    assert loaded.management_url == MANAGEMENT_URL
    assert loaded.lakehouse.s3_endpoint == "http://s3.local:3900"


def test_load_config_does_not_require_admin_secrets(
    tmp_path: Path,
    env_values: dict[str, str],
) -> None:
    path = _write_env(tmp_path, env_values)

    loaded = load_config(env_file=path, lakekeeper_url=None)

    assert loaded.lakehouse.warehouse_rw.access_key_id == env_values["WAREHOUSE_RW_ACCESS_KEY_ID"]


@pytest.mark.parametrize(
    "endpoint",
    ["http://127.0.0.1:3900", "http://localhost:3900"],
)
def test_rejects_loopback_s3_endpoint(
    tmp_path: Path,
    env_values: dict[str, str],
    endpoint: str,
) -> None:
    values = dict(env_values)
    values["LAKEHOUSE_S3_ENDPOINT"] = endpoint
    path = _write_env(tmp_path, values)

    with pytest.raises(BootstrapError, match=r"s3\.local"):
        load_config(env_file=path, lakekeeper_url=None)


@pytest.mark.parametrize(
    "catalog_uri",
    [
        "http://127.0.0.1:8181/iceberg",
        "http://127.0.0.1:8181/catalog/extra",
    ],
)
def test_catalog_uri_must_end_in_catalog(
    tmp_path: Path,
    env_values: dict[str, str],
    catalog_uri: str,
) -> None:
    values = dict(env_values)
    values["LAKEHOUSE_CATALOG_URI"] = catalog_uri
    path = _write_env(tmp_path, values)

    with pytest.raises(BootstrapError, match="/catalog"):
        load_config(env_file=path, lakekeeper_url=None)


def test_catalog_uri_is_validated_even_with_management_override(
    tmp_path: Path,
    env_values: dict[str, str],
) -> None:
    values = dict(env_values)
    values["LAKEHOUSE_CATALOG_URI"] = "http://127.0.0.1:8181/iceberg"
    path = _write_env(tmp_path, values)

    with pytest.raises(BootstrapError, match="/catalog"):
        load_config(env_file=path, lakekeeper_url="http://localhost:9999")


def test_lakekeeper_url_override(
    tmp_path: Path,
    env_values: dict[str, str],
) -> None:
    path = _write_env(tmp_path, env_values)

    loaded = load_config(
        env_file=path,
        lakekeeper_url="http://localhost:9999/",
    )

    assert loaded.management_url == "http://localhost:9999"


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1:8181",
        "http://example.com:8181",
        "http://127.0.0.1:8181/management",
        "http://127.0.0.1:8181?x=1",
        "http://127.0.0.1",
        "http://127.0.0.1:99999",
        "http://127.0.0.1:abc",
        "http://[::1",
    ],
)
def test_rejects_invalid_lakekeeper_url(
    tmp_path: Path,
    env_values: dict[str, str],
    url: str,
) -> None:
    path = _write_env(tmp_path, env_values)

    with pytest.raises(BootstrapError, match="lakekeeper_url"):
        load_config(env_file=path, lakekeeper_url=url)


def test_rejects_lakekeeper_url_credentials(
    tmp_path: Path,
    env_values: dict[str, str],
) -> None:
    path = _write_env(tmp_path, env_values)
    url = "http://" + "user" + ":" + "pass" + "@127.0.0.1:8181"

    with pytest.raises(BootstrapError, match="lakekeeper_url"):
        load_config(env_file=path, lakekeeper_url=url)


def test_main_rejects_malformed_lakekeeper_url_without_traceback(
    tmp_path: Path,
    env_values: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _write_env(tmp_path, env_values)

    assert (
        bootstrap_lakekeeper.main(
            [
                "--env-file",
                str(path),
                "--lakekeeper-url",
                "http://127.0.0.1:99999",
            ]
        )
        == 1
    )
    captured = capsys.readouterr()
    assert "lakekeeper_url" in captured.err
    assert "Traceback" not in captured.err


def test_main_rejects_nonpositive_timeout(
    tmp_path: Path,
    env_values: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _write_env(tmp_path, env_values)

    assert bootstrap_lakekeeper.main(["--env-file", str(path), "--timeout", "0"]) == 1
    assert "--timeout" in capsys.readouterr().err


def test_main_validation_error_hides_other_secret(
    tmp_path: Path,
    env_values: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    values = dict(env_values)
    values["LAKEHOUSE_S3_ENDPOINT"] = "https://s3.local:3900"
    path = _write_env(tmp_path, values)

    assert bootstrap_lakekeeper.main(["--env-file", str(path)]) == 1
    captured = capsys.readouterr()
    assert env_values["WAREHOUSE_RW_SECRET_ACCESS_KEY"] not in captured.err
    assert "Traceback" not in captured.err


def test_main_secret_field_error_hides_secret_value(
    tmp_path: Path,
    env_values: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    values = dict(env_values)
    values["WAREHOUSE_RW_SECRET_ACCESS_KEY"] = "   "
    path = _write_env(tmp_path, values)

    assert bootstrap_lakekeeper.main(["--env-file", str(path)]) == 1
    captured = capsys.readouterr()
    assert "secret_access_key" in captured.err
    assert "secret must not be empty" in captured.err
    assert "Traceback" not in captured.err


def test_main_catches_unavailable_without_traceback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    env_values: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _write_env(tmp_path, env_values)

    def unavailable(*args: Any, **kwargs: Any) -> BootstrapReport:
        raise LakekeeperUnavailable("Lakekeeper is unreachable")

    monkeypatch.setattr(bootstrap_lakekeeper, "run_bootstrap", unavailable)

    assert bootstrap_lakekeeper.main(["--env-file", str(path)]) == 1
    captured = capsys.readouterr()
    assert "error:" in captured.err
    assert "Traceback" not in captured.err
    assert issubclass(LakekeeperUnavailable, BootstrapError)


def test_main_success_summary_is_secret_free(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    env_values: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _write_env(tmp_path, env_values)

    def noop(*args: Any, **kwargs: Any) -> BootstrapReport:
        return BootstrapReport()

    monkeypatch.setattr(bootstrap_lakekeeper, "run_bootstrap", noop)

    assert bootstrap_lakekeeper.main(["--env-file", str(path)]) == 0
    captured = capsys.readouterr()
    assert "lakekeeper-bootstrap:" in captured.out
    assert "mutations=0" in captured.out
    for value in env_values.values():
        if len(value) >= 16:
            assert value not in captured.out
            assert value not in captured.err
