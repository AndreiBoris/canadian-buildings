"""Offline tests for the Garage layout, bucket, key, and lifecycle bootstrap."""

from __future__ import annotations

import json
import secrets
from pathlib import Path
from typing import Any, Final, cast

import httpx
import pytest
from botocore.exceptions import ClientError

from canadian_buildings.lakehouse.settings import RUNTIME_ROLES, S3Role
from infra import bootstrap_garage
from infra.bootstrap_garage import (
    BOOTSTRAP_KEY_NAME,
    BootstrapConfig,
    BootstrapError,
    BootstrapReport,
    GarageAdminClient,
    GarageUnavailable,
    load_config,
    run_bootstrap,
    runtime_keys,
)

ADMIN_URL: Final = "http://127.0.0.1:3903"
CAPACITY: Final = 10 * 1024**3


@pytest.fixture
def env_values() -> dict[str, str]:
    return {
        "GARAGE_ADMIN_URL": ADMIN_URL,
        "GARAGE_ADMIN_TOKEN": secrets.token_hex(32),
        "GARAGE_RPC_SECRET": secrets.token_hex(32),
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
        s3_endpoint=None,
        capacity=CAPACITY,
        zone="dc1",
    )


class FakeGarage:
    """Stateful Garage Admin API v2 fake using the real response field names."""

    def __init__(self) -> None:
        self.node_id = "a" * 64
        self.layout_version = 0
        self.roles: list[dict[str, Any]] = []
        self.staged: list[dict[str, Any]] = []
        self.buckets: dict[str, dict[str, Any]] = {}
        self.keys: dict[str, dict[str, Any]] = {}
        self.lifecycle: dict[str, list[dict[str, Any]]] = {}
        self.health_status = "unavailable"
        self.list_keys_requires_layout = True
        self.apply_fail_after_commit = False
        self.create_key_fail_after_commit = False
        self.fail_import = False
        self.fail_put_lifecycle = False
        self.fail_delete_key = False
        self.omit_secret = False
        self.bucket_error_message: str | None = None
        self.allow_bucket_key_echo_secret = False
        self.health_polls = 0
        self.healthy_after_polls: int | None = None
        self.calls: list[tuple[str, str]] = []
        self.create_bucket_calls = 0
        self.import_key_calls = 0
        self.apply_calls = 0
        self.create_key_calls = 0
        self.delete_key_calls = 0
        self.allow_calls = 0
        self.deny_calls = 0
        self.put_lifecycle_calls = 0
        self.allow_grants: list[tuple[str, str]] = []
        self._bucket_counter = 0
        self._key_counter = 0

    def _next_bucket_id(self) -> str:
        self._bucket_counter += 1
        return f"{self._bucket_counter:064x}"

    def _next_key_id(self) -> str:
        self._key_counter += 1
        return f"GK{self._key_counter:024x}"

    @staticmethod
    def _ok(payload: Any) -> httpx.Response:
        return httpx.Response(200, json=payload)

    @staticmethod
    def _error(status: int, code: str, message: str) -> httpx.Response:
        return httpx.Response(status, json={"code": code, "message": message})

    @staticmethod
    def _body(request: httpx.Request) -> dict[str, Any]:
        if not request.content:
            return {}
        return json.loads(request.content)

    def _layout_payload(self) -> dict[str, Any]:
        return {
            "version": self.layout_version,
            "roles": self.roles,
            "stagedRoleChanges": self.staged,
            "parameters": {"zoneRedundancy": "maximum"},
            "partitionSize": 0,
        }

    def _bucket_payload(self, alias: str) -> dict[str, Any]:
        bucket = self.buckets[alias]
        return {
            "id": bucket["id"],
            "globalAliases": [alias],
            "lifecycleRules": list(self.lifecycle.get(alias, [])),
        }

    def _key_payload(self, access_key_id: str, *, show_secret: bool) -> dict[str, Any]:
        key = self.keys[access_key_id]
        payload: dict[str, Any] = {
            "accessKeyId": access_key_id,
            "name": key["name"],
            "permissions": {"createBucket": key["create_bucket"]},
            "buckets": [],
        }
        if show_secret:
            payload["secretAccessKey"] = key["secret"]
        for bucket_id, permissions in key["buckets"].items():
            if any(permissions.values()):
                payload["buckets"].append({"id": bucket_id, "permissions": dict(permissions)})
        return payload

    def seed_bucket(
        self,
        alias: str,
        lifecycle: list[dict[str, Any]] | None = None,
    ) -> str:
        bucket_id = self._next_bucket_id()
        self.buckets[alias] = {"id": bucket_id}
        if lifecycle is not None:
            self.lifecycle[alias] = list(lifecycle)
        return bucket_id

    def seed_key(
        self,
        access_key_id: str,
        name: str,
        secret: str,
        bucket_id: str | None = None,
        permissions: dict[str, bool] | None = None,
        *,
        create_bucket: bool = False,
    ) -> None:
        self.keys[access_key_id] = {
            "name": name,
            "secret": secret,
            "buckets": {},
            "create_bucket": create_bucket,
        }
        if bucket_id is not None:
            self.keys[access_key_id]["buckets"][bucket_id] = permissions or {
                "read": True,
                "write": True,
                "owner": False,
            }

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        self.calls.append((method, path))

        if method == "GET" and path == "/v2/GetClusterStatus":
            return self._ok(
                {
                    "layoutVersion": self.layout_version,
                    "nodes": [
                        {
                            "id": self.node_id,
                            "isUp": True,
                            "role": self.roles[0] if self.roles else None,
                        }
                    ],
                }
            )
        if method == "GET" and path == "/v2/GetClusterLayout":
            return self._ok(self._layout_payload())
        if method == "POST" and path == "/v2/UpdateClusterLayout":
            body = self._body(request)
            for role in body.get("roles", []):
                self.staged = [
                    staged for staged in self.staged if staged.get("id") != role.get("id")
                ]
                self.staged.append(role)
            return self._ok(self._layout_payload())
        if method == "POST" and path == "/v2/ApplyClusterLayout":
            body = self._body(request)
            version = body.get("version")
            if version != self.layout_version + 1:
                return self._error(500, "InternalError", "Invalid new layout version")
            self.layout_version = version
            self.roles = list(self.staged)
            self.staged = []
            self.health_status = "healthy"
            self.apply_calls += 1
            if self.apply_fail_after_commit:
                raise httpx.ConnectError("lost response")
            return self._ok({"message": ["ok"], "layout": self._layout_payload()})
        if method == "GET" and path == "/v2/GetClusterLayoutHistory":
            return self._ok(
                {
                    "currentVersion": self.layout_version,
                    "minAck": self.layout_version,
                    "versions": [],
                }
            )
        if method == "GET" and path == "/v2/GetClusterHealth":
            self.health_polls += 1
            if (
                self.healthy_after_polls is not None
                and self.health_polls < self.healthy_after_polls
            ):
                return self._ok(
                    {
                        "status": "unavailable",
                        "partitions": 0,
                        "partitionsQuorum": 0,
                    }
                )
            partitions = 256 if self.roles else 0
            return self._ok(
                {
                    "status": self.health_status,
                    "partitions": partitions,
                    "partitionsQuorum": partitions,
                }
            )
        if method == "GET" and path == "/v2/GetBucketInfo":
            if self.bucket_error_message is not None:
                return self._error(500, "InternalError", self.bucket_error_message)
            alias = request.url.params.get("globalAlias", "")
            if alias not in self.buckets:
                return self._error(404, "NoSuchBucket", "bucket not found")
            return self._ok(self._bucket_payload(alias))
        if method == "POST" and path == "/v2/CreateBucket":
            alias = self._body(request).get("globalAlias", "")
            if alias in self.buckets:
                return self._error(409, "BucketAlreadyExists", "bucket exists")
            self.seed_bucket(alias)
            self.create_bucket_calls += 1
            return self._ok(self._bucket_payload(alias))
        if method == "GET" and path == "/v2/ListKeys":
            if self.list_keys_requires_layout and self.layout_version == 0:
                return self._error(500, "InternalError", "Layout not ready")
            return self._ok(
                [{"id": key_id, "name": key["name"]} for key_id, key in self.keys.items()]
            )
        if method == "GET" and path == "/v2/GetKeyInfo":
            access_key_id = request.url.params.get("id", "")
            if access_key_id not in self.keys:
                return self._error(404, "NoSuchAccessKey", "key not found")
            show_secret = request.url.params.get("showSecretKey") == "true"
            return self._ok(
                self._key_payload(
                    access_key_id,
                    show_secret=show_secret and not self.omit_secret,
                )
            )
        if method == "POST" and path == "/v2/ImportKey":
            body = self._body(request)
            access_key_id = body.get("accessKeyId", "")
            if access_key_id in self.keys:
                return self._error(409, "KeyAlreadyExists", "key exists")
            if self.fail_import:
                return self._error(500, "InternalError", "import failed")
            self.seed_key(
                access_key_id,
                body.get("name", ""),
                body.get("secretAccessKey", ""),
            )
            self.import_key_calls += 1
            return self._ok(self._key_payload(access_key_id, show_secret=False))
        if method == "POST" and path == "/v2/CreateKey":
            name = self._body(request).get("name", "")
            access_key_id = self._next_key_id()
            secret = secrets.token_hex(32)
            self.seed_key(access_key_id, name, secret)
            self.create_key_calls += 1
            if self.create_key_fail_after_commit:
                raise httpx.ConnectError("lost response")
            return self._ok(
                {
                    "accessKeyId": access_key_id,
                    "secretAccessKey": secret,
                    "name": name,
                }
            )
        if method == "POST" and path == "/v2/DeleteKey":
            access_key_id = request.url.params.get("id", "")
            if access_key_id not in self.keys:
                return self._error(404, "NoSuchAccessKey", "key not found")
            if self.fail_delete_key:
                return self._error(500, "InternalError", "delete failed")
            del self.keys[access_key_id]
            self.delete_key_calls += 1
            return self._ok({})
        if method == "POST" and path == "/v2/UpdateKey":
            access_key_id = request.url.params.get("id", "")
            if access_key_id not in self.keys:
                return self._error(404, "NoSuchAccessKey", "key not found")
            body = self._body(request)
            if "name" in body:
                self.keys[access_key_id]["name"] = body["name"]
            deny = body.get("deny") or {}
            if deny.get("createBucket") is True:
                self.keys[access_key_id]["create_bucket"] = False
            allow = body.get("allow") or {}
            if allow.get("createBucket") is True:
                self.keys[access_key_id]["create_bucket"] = True
            return self._ok(self._key_payload(access_key_id, show_secret=False))
        if method == "POST" and path in {"/v2/AllowBucketKey", "/v2/DenyBucketKey"}:
            body = self._body(request)
            access_key_id = body.get("accessKeyId", "")
            bucket_id = body.get("bucketId", "")
            if access_key_id not in self.keys:
                return self._error(404, "NoSuchAccessKey", "key not found")
            permissions = self.keys[access_key_id]["buckets"].setdefault(
                bucket_id,
                {"read": False, "write": False, "owner": False},
            )
            requested = body.get("permissions") or {}
            if path == "/v2/AllowBucketKey":
                if (
                    self.allow_bucket_key_echo_secret
                    and self.keys[access_key_id]["name"] == BOOTSTRAP_KEY_NAME
                ):
                    return self._error(
                        500,
                        "InternalError",
                        f"denied for {self.keys[access_key_id]['secret']}",
                    )
                self.allow_calls += 1
                self.allow_grants.append((self.keys[access_key_id]["name"], bucket_id))
                for name in ("read", "write", "owner"):
                    if requested.get(name):
                        permissions[name] = True
            else:
                self.deny_calls += 1
                for name in ("read", "write", "owner"):
                    if requested.get(name):
                        permissions[name] = False
            return self._ok({})

        return self._error(404, "NotFound", f"unknown endpoint {method} {path}")


@pytest.fixture
def fake() -> FakeGarage:
    return FakeGarage()


class FakeS3:
    """Minimal boto3 S3 lifecycle fake backed by the Garage fake's state."""

    def __init__(self, garage: FakeGarage) -> None:
        self.garage = garage
        self.closed = False
        self.put_payloads: list[dict[str, Any]] = []

    def put_bucket_lifecycle_configuration(
        self,
        *,
        Bucket: str,
        LifecycleConfiguration: dict[str, Any],
    ) -> None:
        self.garage.put_lifecycle_calls += 1
        self.put_payloads.append(LifecycleConfiguration)
        if self.garage.fail_put_lifecycle:
            raise RuntimeError("put failed")
        self.garage.lifecycle[Bucket] = list(LifecycleConfiguration["Rules"])

    def get_bucket_lifecycle_configuration(self, *, Bucket: str) -> dict[str, Any]:
        rules = self.garage.lifecycle.get(Bucket)
        if not rules:
            raise ClientError(
                {"Error": {"Code": "NoSuchLifecycleConfiguration"}},
                "GetBucketLifecycleConfiguration",
            )
        return {"Rules": rules}

    def delete_bucket_lifecycle(self, *, Bucket: str) -> None:
        self.garage.lifecycle.pop(Bucket, None)

    def close(self) -> None:
        self.closed = True


def _run(fake: FakeGarage, config: BootstrapConfig) -> tuple[BootstrapReport, FakeS3]:
    admin = GarageAdminClient(
        ADMIN_URL,
        "test-token",
        transport=httpx.MockTransport(fake.handle),
    )
    s3 = FakeS3(fake)
    try:
        report = run_bootstrap(
            config,
            admin_client=admin,
            s3_client_factory=lambda *_: s3,
            sleep=lambda _: None,
        )
    finally:
        admin.close()
    return report, s3


def _run_with_factory(
    fake: FakeGarage,
    config: BootstrapConfig,
    factory: Any,
) -> BootstrapReport:
    admin = GarageAdminClient(
        ADMIN_URL,
        "test-token",
        transport=httpx.MockTransport(fake.handle),
    )
    try:
        return run_bootstrap(
            config,
            admin_client=admin,
            s3_client_factory=factory,
            sleep=lambda _: None,
        )
    finally:
        admin.close()


def _seed_ready(fake: FakeGarage, config: BootstrapConfig) -> dict[str, str]:
    fake.layout_version = 1
    fake.roles = [
        {
            "id": fake.node_id,
            "zone": "dc1",
            "tags": [],
            "capacity": config.capacity,
        }
    ]
    fake.health_status = "healthy"
    bucket_ids: dict[str, str] = {}
    for alias in (
        config.lakehouse.buckets.landing,
        config.lakehouse.buckets.warehouse,
        config.lakehouse.buckets.serving,
    ):
        bucket_ids[alias] = fake.seed_bucket(alias)
    for runtime_key in runtime_keys(config.lakehouse):
        fake.seed_key(
            runtime_key.key.access_key_id,
            runtime_key.name,
            runtime_key.key.secret_access_key.get_secret_value(),
            bucket_ids[runtime_key.bucket],
        )
    fake.lifecycle[config.lakehouse.buckets.landing] = [
        {
            "ID": bootstrap_garage.LANDING_LIFECYCLE_ID,
            "Status": "Enabled",
            "Filter": {"Prefix": ""},
            "Expiration": {"Days": bootstrap_garage.LANDING_LIFECYCLE_DAYS},
        }
    ]
    return bucket_ids


def _counters(fake: FakeGarage) -> dict[str, int]:
    return {
        "create_bucket": fake.create_bucket_calls,
        "import_key": fake.import_key_calls,
        "apply": fake.apply_calls,
        "create_key": fake.create_key_calls,
        "delete_key": fake.delete_key_calls,
        "allow": fake.allow_calls,
        "deny": fake.deny_calls,
        "put_lifecycle": fake.put_lifecycle_calls,
    }


def test_first_run_converges(fake: FakeGarage, config: BootstrapConfig) -> None:
    report, s3 = _run(fake, config)

    assert report.layout_applied is True
    assert fake.layout_version == 1
    assert fake.roles[0]["capacity"] == config.capacity
    assert set(fake.buckets) == {
        config.lakehouse.buckets.landing,
        config.lakehouse.buckets.warehouse,
        config.lakehouse.buckets.serving,
    }
    expected_ids = {runtime_key.key.access_key_id for runtime_key in runtime_keys(config.lakehouse)}
    assert set(fake.keys) == expected_ids
    for runtime_key in runtime_keys(config.lakehouse):
        bucket_id = fake.buckets[runtime_key.bucket]["id"]
        assert fake.keys[runtime_key.key.access_key_id]["buckets"][bucket_id] == {
            "read": True,
            "write": True,
            "owner": False,
        }
        assert fake.keys[runtime_key.key.access_key_id]["create_bucket"] is False
    assert fake.lifecycle[config.lakehouse.buckets.landing][0]["Expiration"] == {"Days": 30}
    assert config.lakehouse.buckets.warehouse not in fake.lifecycle
    assert config.lakehouse.buckets.serving not in fake.lifecycle
    assert all(key["name"] != BOOTSTRAP_KEY_NAME for key in fake.keys.values())
    assert s3.closed is True


def test_runtime_keys_follow_the_canonical_roles(config: BootstrapConfig) -> None:
    keys = runtime_keys(config.lakehouse)

    assert [runtime_key.name for runtime_key in keys] == list(RUNTIME_ROLES)
    for runtime_key in keys:
        role = cast(S3Role, runtime_key.name)
        assert runtime_key.bucket == config.lakehouse.bucket_for(role)
        assert runtime_key.key == config.lakehouse.scoped_key(role)


def test_second_run_is_zero_mutation(fake: FakeGarage, config: BootstrapConfig) -> None:
    _run(fake, config)
    before = _counters(fake)

    report, s3 = _run(fake, config)

    assert report.layout_applied is False
    assert report.lifecycle_noop is True
    assert fake.layout_version == 1
    assert _counters(fake) == before
    assert s3.put_payloads == []
    assert all(key["name"] != BOOTSTRAP_KEY_NAME for key in fake.keys.values())


def test_leftover_bootstrap_key_is_swept_after_layout(
    fake: FakeGarage, config: BootstrapConfig
) -> None:
    bucket_id = fake.seed_bucket(config.lakehouse.buckets.landing)
    fake.seed_key(
        "GK" + "b" * 24,
        BOOTSTRAP_KEY_NAME,
        secrets.token_hex(32),
        bucket_id,
        {"read": True, "write": True, "owner": True},
    )

    _run(fake, config)

    assert all(key["name"] != BOOTSTRAP_KEY_NAME for key in fake.keys.values())


def test_ambiguous_create_key_still_sweeps(fake: FakeGarage, config: BootstrapConfig) -> None:
    fake.create_key_fail_after_commit = True

    with pytest.raises(BootstrapError):
        _run(fake, config)

    assert all(key["name"] != BOOTSTRAP_KEY_NAME for key in fake.keys.values())


def test_lifecycle_failure_deletes_ephemeral_key(fake: FakeGarage, config: BootstrapConfig) -> None:
    fake.fail_put_lifecycle = True

    with pytest.raises(BootstrapError):
        _run(fake, config)

    assert all(key["name"] != BOOTSTRAP_KEY_NAME for key in fake.keys.values())


def test_ephemeral_secret_is_redacted_when_lifecycle_client_fails(
    fake: FakeGarage,
    config: BootstrapConfig,
) -> None:
    _seed_ready(fake, config)
    fake.lifecycle.pop(config.lakehouse.buckets.landing)
    captured: dict[str, str] = {}

    def failing_factory(access_key_id: str, secret: str, *_: Any) -> Any:
        captured["key_id"] = access_key_id
        captured["secret"] = secret
        raise RuntimeError(f"factory rejected {access_key_id} {secret}")

    with pytest.raises(BootstrapError) as exc_info:
        _run_with_factory(fake, config, failing_factory)

    message = str(exc_info.value)
    assert "failed to create Garage lifecycle S3 client: RuntimeError" in message
    assert captured["secret"] not in message
    assert "***" in message
    assert captured["key_id"] in message
    assert all(key["name"] != BOOTSTRAP_KEY_NAME for key in fake.keys.values())


def test_lifecycle_api_error_redacts_ephemeral_secret(
    fake: FakeGarage,
    config: BootstrapConfig,
) -> None:
    _seed_ready(fake, config)
    fake.lifecycle.pop(config.lakehouse.buckets.landing)
    captured: dict[str, str] = {}

    class FailingS3:
        def put_bucket_lifecycle_configuration(
            self,
            *,
            Bucket: str,
            LifecycleConfiguration: dict[str, Any],
        ) -> None:
            raise RuntimeError(f"put failed for {captured['key_id']} using {captured['secret']}")

        def close(self) -> None:
            pass

    def factory(access_key_id: str, secret: str, *_: Any) -> Any:
        captured["key_id"] = access_key_id
        captured["secret"] = secret
        return FailingS3()

    with pytest.raises(BootstrapError) as exc_info:
        _run_with_factory(fake, config, factory)

    message = str(exc_info.value)
    assert captured["secret"] not in message
    assert "***" in message
    assert captured["key_id"] in message
    assert all(key["name"] != BOOTSTRAP_KEY_NAME for key in fake.keys.values())


def test_factory_error_preserves_non_secret_detail(
    fake: FakeGarage,
    config: BootstrapConfig,
) -> None:
    _seed_ready(fake, config)
    fake.lifecycle.pop(config.lakehouse.buckets.landing)

    def failing_factory(*_: Any) -> Any:
        raise RuntimeError("extension failed")

    with pytest.raises(BootstrapError) as exc_info:
        _run_with_factory(fake, config, failing_factory)

    message = str(exc_info.value)
    assert "failed to create Garage lifecycle S3 client: RuntimeError: extension failed" in message
    assert exc_info.value.__cause__ is None


def test_cleanup_failure_does_not_leak_ephemeral_secret_in_context(
    fake: FakeGarage,
    config: BootstrapConfig,
) -> None:
    _seed_ready(fake, config)
    fake.lifecycle.pop(config.lakehouse.buckets.landing)
    fake.allow_bucket_key_echo_secret = True
    fake.fail_delete_key = True

    with pytest.raises(BootstrapError) as exc_info:
        _run(fake, config)

    exc = exc_info.value
    message = str(exc)
    stranded = {
        key_id: key for key_id, key in fake.keys.items() if key["name"] == BOOTSTRAP_KEY_NAME
    }
    assert len(stranded) == 1
    key_id, key = next(iter(stranded.items()))
    assert key_id in message
    assert key["secret"] not in message
    assert key["secret"] not in repr(exc.__context__)

    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        assert key["secret"] not in repr(current)
        current = current.__context__


def test_cleanup_failure_reports_stranded_key_id(fake: FakeGarage, config: BootstrapConfig) -> None:
    fake.fail_put_lifecycle = True
    fake.fail_delete_key = True

    with pytest.raises(BootstrapError) as exc_info:
        _run(fake, config)

    message = str(exc_info.value)
    assert "failed to delete bootstrap_lifecycle" in message
    stranded = {
        key_id: key for key_id, key in fake.keys.items() if key["name"] == BOOTSTRAP_KEY_NAME
    }
    assert len(stranded) == 1
    key_id, key = next(iter(stranded.items()))
    assert key_id in message
    assert key["secret"] not in message


def test_revokes_owner_extra_bucket_and_create_bucket(
    fake: FakeGarage, config: BootstrapConfig
) -> None:
    bucket_ids = {
        alias: fake.seed_bucket(alias)
        for alias in (
            config.lakehouse.buckets.landing,
            config.lakehouse.buckets.warehouse,
            config.lakehouse.buckets.serving,
        )
    }
    landing = config.lakehouse.landing_rw
    fake.seed_key(
        landing.access_key_id,
        "landing_rw",
        landing.secret_access_key.get_secret_value(),
        bucket_ids[config.lakehouse.buckets.landing],
        {"read": True, "write": True, "owner": True},
        create_bucket=True,
    )
    fake.keys[landing.access_key_id]["buckets"][bucket_ids[config.lakehouse.buckets.warehouse]] = {
        "read": True,
        "write": False,
        "owner": False,
    }

    _run(fake, config)

    expected_bucket = bucket_ids[config.lakehouse.buckets.landing]
    assert fake.keys[landing.access_key_id]["buckets"][expected_bucket] == {
        "read": True,
        "write": True,
        "owner": False,
    }
    assert fake.keys[landing.access_key_id]["buckets"][
        bucket_ids[config.lakehouse.buckets.warehouse]
    ] == {"read": False, "write": False, "owner": False}
    assert fake.keys[landing.access_key_id]["create_bucket"] is False


def test_rotation_imports_new_key_before_pruning_old(
    fake: FakeGarage, config: BootstrapConfig
) -> None:
    bucket_ids = {
        alias: fake.seed_bucket(alias)
        for alias in (
            config.lakehouse.buckets.landing,
            config.lakehouse.buckets.warehouse,
            config.lakehouse.buckets.serving,
        )
    }
    old_id = "GK" + "c" * 24
    landing = config.lakehouse.landing_rw
    fake.seed_key(
        old_id,
        "landing_rw",
        secrets.token_hex(32),
        bucket_ids[config.lakehouse.buckets.landing],
    )

    _run(fake, config)

    assert old_id not in fake.keys
    assert landing.access_key_id in fake.keys


def test_failed_import_leaves_old_key(fake: FakeGarage, config: BootstrapConfig) -> None:
    bucket_ids = {
        alias: fake.seed_bucket(alias)
        for alias in (
            config.lakehouse.buckets.landing,
            config.lakehouse.buckets.warehouse,
            config.lakehouse.buckets.serving,
        )
    }
    old_id = "GK" + "d" * 24
    fake.seed_key(
        old_id,
        "landing_rw",
        secrets.token_hex(32),
        bucket_ids[config.lakehouse.buckets.landing],
    )
    fake.fail_import = True

    with pytest.raises(BootstrapError):
        _run(fake, config)

    assert old_id in fake.keys


def test_secret_mismatch_reports_rotation_guidance(
    fake: FakeGarage, config: BootstrapConfig
) -> None:
    bucket_id = fake.seed_bucket(config.lakehouse.buckets.landing)
    landing = config.lakehouse.landing_rw
    fake.seed_key(
        landing.access_key_id,
        "landing_rw",
        "different-secret",
        bucket_id,
    )

    with pytest.raises(BootstrapError) as exc_info:
        _run(fake, config)

    message = str(exc_info.value)
    assert "--force" in message
    assert "infra-reset" in message
    assert landing.access_key_id in fake.keys


def test_already_applied_layout_is_not_reapplied(fake: FakeGarage, config: BootstrapConfig) -> None:
    _seed_ready(fake, config)
    before = fake.apply_calls

    report, _ = _run(fake, config)

    assert report.layout_applied is False
    assert fake.apply_calls == before


def test_ambiguous_apply_is_not_retried(fake: FakeGarage, config: BootstrapConfig) -> None:
    fake.apply_fail_after_commit = True

    report, _ = _run(fake, config)

    assert report.layout_applied is True
    assert fake.layout_version == 1
    assert fake.apply_calls == 1


def test_clears_warehouse_and_serving_lifecycle_rules(
    fake: FakeGarage, config: BootstrapConfig
) -> None:
    bucket_ids = {
        alias: fake.seed_bucket(alias)
        for alias in (
            config.lakehouse.buckets.landing,
            config.lakehouse.buckets.warehouse,
            config.lakehouse.buckets.serving,
        )
    }
    wrong_rule = [{"ID": "wrong", "Status": "Enabled", "Expiration": {"Days": 7}}]
    fake.lifecycle[config.lakehouse.buckets.landing] = wrong_rule
    fake.lifecycle[config.lakehouse.buckets.warehouse] = wrong_rule
    fake.lifecycle[config.lakehouse.buckets.serving] = wrong_rule

    _run(fake, config)

    assert fake.lifecycle[config.lakehouse.buckets.landing][0]["Expiration"] == {"Days": 30}
    assert config.lakehouse.buckets.warehouse not in fake.lifecycle
    assert config.lakehouse.buckets.serving not in fake.lifecycle
    assert bucket_ids[config.lakehouse.buckets.landing]


def test_clears_only_buckets_needing_lifecycle_mutation(
    fake: FakeGarage, config: BootstrapConfig
) -> None:
    landing_rule = [
        {
            "ID": bootstrap_garage.LANDING_LIFECYCLE_ID,
            "Status": "Enabled",
            "Filter": {"Prefix": ""},
            "Expiration": {"Days": bootstrap_garage.LANDING_LIFECYCLE_DAYS},
        }
    ]
    fake.seed_bucket(config.lakehouse.buckets.landing, landing_rule)
    warehouse_id = fake.seed_bucket(
        config.lakehouse.buckets.warehouse,
        [{"ID": "wrong", "Status": "Enabled", "Expiration": {"Days": 7}}],
    )
    fake.seed_bucket(config.lakehouse.buckets.serving)

    _run(fake, config)

    assert fake.put_lifecycle_calls == 0
    assert config.lakehouse.buckets.warehouse not in fake.lifecycle
    bootstrap_grants = {
        bucket_id for name, bucket_id in fake.allow_grants if name == BOOTSTRAP_KEY_NAME
    }
    assert bootstrap_grants == {warehouse_id}


def test_null_prefix_rule_is_noop(fake: FakeGarage, config: BootstrapConfig) -> None:
    fake.seed_bucket(
        config.lakehouse.buckets.landing,
        [
            {
                "Status": "Enabled",
                "Filter": {"Prefix": None},
                "Prefix": None,
                "Expiration": {"Days": 30},
            }
        ],
    )
    fake.seed_bucket(config.lakehouse.buckets.warehouse)
    fake.seed_bucket(config.lakehouse.buckets.serving)

    report, _ = _run(fake, config)

    assert report.lifecycle_noop is True
    assert fake.create_key_calls == 0
    assert fake.put_lifecycle_calls == 0


def test_filtered_landing_rule_is_replaced(fake: FakeGarage, config: BootstrapConfig) -> None:
    fake.seed_bucket(
        config.lakehouse.buckets.landing,
        [
            {
                "Status": "Enabled",
                "Filter": {"ObjectSizeGreaterThan": 1000},
                "Expiration": {"Days": 30},
            }
        ],
    )

    _run(fake, config)

    assert fake.put_lifecycle_calls == 1
    assert fake.lifecycle[config.lakehouse.buckets.landing][0]["Filter"] == {"Prefix": ""}


@pytest.mark.parametrize(
    "rule",
    [
        {
            "Status": "Enabled",
            "Filter": {"Prefix": ""},
            "Expiration": {"Days": 30, "Date": "2027-01-01T00:00:00Z"},
        },
        {
            "Status": "Enabled",
            "Filter": {"Prefix": ""},
            "Expiration": {"Days": 30},
            "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 7},
        },
        {
            "Status": "Enabled",
            "Filter": {"Prefix": ""},
            "Expiration": {"Days": 30, "ExpiredObjectDeleteMarker": True},
        },
    ],
)
def test_noncanonical_landing_rules_are_replaced(
    fake: FakeGarage,
    config: BootstrapConfig,
    rule: dict[str, Any],
) -> None:
    fake.seed_bucket(config.lakehouse.buckets.landing, [rule])

    _run(fake, config)

    assert fake.put_lifecycle_calls == 1
    assert fake.lifecycle[config.lakehouse.buckets.landing][0]["Expiration"] == {"Days": 30}


def test_missing_secret_access_key_fails_closed(fake: FakeGarage, config: BootstrapConfig) -> None:
    fake.omit_secret = True

    with pytest.raises(BootstrapError) as exc_info:
        _run(fake, config)

    assert "secretAccessKey" in str(exc_info.value)


def test_cleanup_reports_created_key_id_when_list_keys_fails() -> None:
    class FailingAdmin:
        def delete_key(self, access_key_id: str) -> None:
            raise BootstrapError("delete failed")

        def list_keys(self) -> list[dict[str, Any]]:
            raise BootstrapError("list failed")

    key_id = "GK" + "f" * 24
    with pytest.raises(BootstrapError) as exc_info:
        bootstrap_garage._cleanup_ephemeral(
            cast(Any, FailingAdmin()),
            key_id,
            lambda _: None,
        )

    assert key_id in str(exc_info.value)


def test_already_applied_layout_waits_for_quorum(fake: FakeGarage, config: BootstrapConfig) -> None:
    fake.layout_version = 1
    fake.roles = [
        {
            "id": fake.node_id,
            "zone": "dc1",
            "tags": [],
            "capacity": config.capacity,
        }
    ]
    fake.health_status = "healthy"
    fake.healthy_after_polls = 2

    report, _ = _run(fake, config)

    assert report.layout_applied is False
    assert fake.health_polls >= 2


def test_unknown_extra_key_fails_closed(fake: FakeGarage, config: BootstrapConfig) -> None:
    fake.seed_bucket(config.lakehouse.buckets.landing)
    fake.seed_key("GK" + "e" * 24, "manual", secrets.token_hex(32))

    with pytest.raises(BootstrapError) as exc_info:
        _run(fake, config)

    assert "unexpected Garage key set" in str(exc_info.value)
    assert "GK" + "e" * 24 in fake.keys


def test_lifecycle_payload_uses_filter_xml(fake: FakeGarage, config: BootstrapConfig) -> None:
    _, s3 = _run(fake, config)

    rule = s3.put_payloads[0]["Rules"][0]
    assert rule["Filter"] == {"Prefix": ""}
    assert rule["Expiration"] == {"Days": 30}
    assert "Prefix" not in rule


def test_bootstrap_error_redacts_admin_secrets(
    fake: FakeGarage,
    config: BootstrapConfig,
    env_values: dict[str, str],
) -> None:
    fake.bucket_error_message = (
        f"denied for {env_values['GARAGE_ADMIN_TOKEN']} and {env_values['GARAGE_RPC_SECRET']}"
    )

    with pytest.raises(BootstrapError) as exc_info:
        _run(fake, config)

    message = str(exc_info.value)
    assert env_values["GARAGE_ADMIN_TOKEN"] not in message
    assert env_values["GARAGE_RPC_SECRET"] not in message
    assert "***" in message
    assert "Garage admin GET /v2/GetBucketInfo failed with 500" in message


def test_error_message_contains_no_secrets(
    fake: FakeGarage,
    config: BootstrapConfig,
    env_values: dict[str, str],
) -> None:
    fake.fail_put_lifecycle = True

    with pytest.raises(BootstrapError) as exc_info:
        _run(fake, config)

    message = str(exc_info.value)
    for value in env_values.values():
        if len(value) >= 16:
            assert value not in message


def test_env_file_wins_over_ambient_exports(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    env_values: dict[str, str],
) -> None:
    monkeypatch.setenv("GARAGE_ADMIN_TOKEN", "ambient-token")
    monkeypatch.setenv("LANDING_RW_ACCESS_KEY_ID", f"GK{'9' * 24}")
    path = _write_env(tmp_path, env_values)

    loaded = load_config(
        env_file=path,
        s3_endpoint=None,
        capacity=CAPACITY,
        zone="dc1",
    )

    assert loaded.admin.token.get_secret_value() == env_values["GARAGE_ADMIN_TOKEN"]
    assert loaded.lakehouse.landing_rw.access_key_id == env_values["LANDING_RW_ACCESS_KEY_ID"]


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://127.0.0.1:3900",
        "http://example.com:3900",
        "http://127.0.0.1",
    ],
)
def test_rejects_non_local_s3_endpoint(
    endpoint: str,
    tmp_path: Path,
    env_values: dict[str, str],
) -> None:
    path = _write_env(tmp_path, env_values)

    with pytest.raises(BootstrapError):
        load_config(
            env_file=path,
            s3_endpoint=endpoint,
            capacity=CAPACITY,
            zone="dc1",
        )


def test_mismatch_error_contains_no_secret(
    fake: FakeGarage,
    config: BootstrapConfig,
    env_values: dict[str, str],
) -> None:
    bucket_id = fake.seed_bucket(config.lakehouse.buckets.landing)
    landing = config.lakehouse.landing_rw
    fake.seed_key(landing.access_key_id, "landing_rw", "different-secret", bucket_id)

    with pytest.raises(BootstrapError) as exc_info:
        _run(fake, config)

    message = str(exc_info.value)
    assert env_values["LANDING_RW_SECRET_ACCESS_KEY"] not in message
    assert "different-secret" not in message


def test_main_rejects_nonpositive_timeout(
    tmp_path: Path,
    env_values: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _write_env(tmp_path, env_values)

    assert bootstrap_garage.main(["--env-file", str(path), "--timeout", "0"]) == 1
    assert "--timeout" in capsys.readouterr().err


def test_main_validation_error_hides_secret(
    tmp_path: Path,
    env_values: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    values = dict(env_values)
    values["GARAGE_RPC_SECRET"] = "not-a-valid-secret"
    path = _write_env(tmp_path, values)

    assert bootstrap_garage.main(["--env-file", str(path)]) == 1
    captured = capsys.readouterr()
    assert "not-a-valid-secret" not in captured.err


def test_main_catches_unavailable_without_traceback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    env_values: dict[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _write_env(tmp_path, env_values)

    def unavailable(*args: Any, **kwargs: Any) -> BootstrapReport:
        raise GarageUnavailable("Garage is unreachable")

    monkeypatch.setattr(bootstrap_garage, "run_bootstrap", unavailable)

    assert bootstrap_garage.main(["--env-file", str(path)]) == 1
    captured = capsys.readouterr()
    assert "error:" in captured.err
    assert "Traceback" not in captured.err
    assert issubclass(GarageUnavailable, BootstrapError)
