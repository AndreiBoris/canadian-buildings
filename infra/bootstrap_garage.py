"""Idempotent Garage layout, bucket, key, and lifecycle bootstrap.

The module talks to the Garage Admin API v2 and S3. It is host-only tooling:
``make infra-bootstrap-garage`` passes the shared env file explicitly, and no
secret is written to disk or printed.
"""

from __future__ import annotations

import argparse
import contextlib
import secrets
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, NoReturn, cast

import boto3
import httpx
from botocore.config import Config
from botocore.exceptions import ClientError
from pydantic import ValidationError

from canadian_buildings.env_file import default_write_env_file
from canadian_buildings.lakehouse.redaction import redact_secrets
from canadian_buildings.lakehouse.settings import (
    RUNTIME_ROLES,
    LakehouseSettings,
    ScopedKey,
    validate_s3_endpoint,
)
from infra.settings import GarageAdminSettings

BOOTSTRAP_KEY_NAME: Final = "bootstrap_lifecycle"
LANDING_LIFECYCLE_ID: Final = "landing-30-day-expiration"
LANDING_LIFECYCLE_DAYS: Final = 30
DEFAULT_LAYOUT_CAPACITY: Final = 10 * 1024**3
DEFAULT_LAYOUT_ZONE: Final = "dc1"
DEFAULT_S3_ENDPOINT: Final = "http://127.0.0.1:3900"
DEFAULT_TIMEOUT_SECONDS: Final = 60.0
ADMIN_ATTEMPTS: Final = 30
LAYOUT_ATTEMPTS: Final = 60
RETRY_SLEEP_SECONDS: Final = 1.0

S3ClientFactory = Callable[[str, str, str, str], Any]
Sleep = Callable[[float], None]


class BootstrapError(RuntimeError):
    """A sanitized bootstrap failure safe to print."""


class GarageUnavailable(BootstrapError):
    """The Garage Admin API could not be reached."""


@dataclass(frozen=True)
class BootstrapConfig:
    """Resolved inputs for one bootstrap run."""

    admin: GarageAdminSettings
    lakehouse: LakehouseSettings
    s3_endpoint: str = DEFAULT_S3_ENDPOINT
    capacity: int = DEFAULT_LAYOUT_CAPACITY
    zone: str = DEFAULT_LAYOUT_ZONE


@dataclass(frozen=True)
class RuntimeKey:
    """One canonical bucket-scoped runtime key."""

    name: str
    bucket: str
    key: ScopedKey


@dataclass
class BootstrapReport:
    """Secret-free summary of one bootstrap run."""

    layout_applied: bool = False
    buckets_created: int = 0
    keys_imported: int = 0
    keys_pruned: int = 0
    permissions_reconciled: int = 0
    lifecycle_updated: bool = False
    lifecycle_cleared: int = 0
    lifecycle_noop: bool = False
    ephemeral_key_deleted: bool = False


class GarageAdminClient:
    """Minimal Garage Admin API v2 client with sanitized failures."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            transport=transport,
            timeout=timeout,
        )

    def close(self) -> None:
        self._client.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json_body: Mapping[str, Any] | None = None,
        allow: tuple[int, ...] = (200,),
    ) -> httpx.Response:
        try:
            response = self._client.request(method, path, params=params, json=json_body)
        except httpx.HTTPError as exc:
            raise GarageUnavailable(
                f"Garage admin {method} {path} failed: {type(exc).__name__}"
            ) from exc
        if response.status_code not in allow:
            raise BootstrapError(self._error_message(method, path, response))
        return response

    @staticmethod
    def _error_message(method: str, path: str, response: httpx.Response) -> str:
        code = ""
        message = ""
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            code = str(payload.get("code", "")).strip()
            message = str(payload.get("message", "")).strip()
        detail = " ".join(part for part in (code, message) if part)
        if not detail:
            detail = response.reason_phrase or "request failed"
        return f"Garage admin {method} {path} failed with {response.status_code}: {detail}"

    @staticmethod
    def _json(response: httpx.Response) -> Any:
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise BootstrapError("Garage admin returned malformed JSON") from exc

    def cluster_status(self) -> dict[str, Any]:
        return cast(
            dict[str, Any],
            self._json(self._request("GET", "/v2/GetClusterStatus")),
        )

    def cluster_layout(self) -> dict[str, Any]:
        return cast(
            dict[str, Any],
            self._json(self._request("GET", "/v2/GetClusterLayout")),
        )

    def cluster_layout_history(self) -> dict[str, Any]:
        return cast(
            dict[str, Any],
            self._json(self._request("GET", "/v2/GetClusterLayoutHistory")),
        )

    def cluster_health(self) -> dict[str, Any]:
        return cast(
            dict[str, Any],
            self._json(self._request("GET", "/v2/GetClusterHealth")),
        )

    def update_layout(self, roles: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        return cast(
            dict[str, Any],
            self._json(
                self._request(
                    "POST",
                    "/v2/UpdateClusterLayout",
                    json_body={"roles": list(roles)},
                )
            ),
        )

    def apply_layout(self, version: int) -> dict[str, Any]:
        return cast(
            dict[str, Any],
            self._json(
                self._request(
                    "POST",
                    "/v2/ApplyClusterLayout",
                    json_body={"version": version},
                )
            ),
        )

    def get_bucket_info(self, global_alias: str) -> dict[str, Any] | None:
        response = self._request(
            "GET",
            "/v2/GetBucketInfo",
            params={"globalAlias": global_alias},
            allow=(200, 404),
        )
        if response.status_code == 404:
            return None
        return cast(dict[str, Any], self._json(response))

    def create_bucket(self, global_alias: str) -> dict[str, Any]:
        response = self._request(
            "POST",
            "/v2/CreateBucket",
            json_body={"globalAlias": global_alias},
            allow=(200, 409),
        )
        if response.status_code == 409:
            info = self.get_bucket_info(global_alias)
            if info is None:
                raise BootstrapError(f"Garage reported {global_alias} exists but cannot read it")
            return info
        return cast(dict[str, Any], self._json(response))

    def list_keys(self) -> list[dict[str, Any]]:
        payload = self._json(self._request("GET", "/v2/ListKeys"))
        if not isinstance(payload, list):
            raise BootstrapError("Garage admin returned an unexpected key list")
        return [cast(dict[str, Any], item) for item in payload if isinstance(item, dict)]

    def get_key_info(
        self,
        access_key_id: str,
        *,
        show_secret: bool = False,
    ) -> dict[str, Any] | None:
        params = {"id": access_key_id}
        if show_secret:
            params["showSecretKey"] = "true"
        response = self._request(
            "GET",
            "/v2/GetKeyInfo",
            params=params,
            allow=(200, 404),
        )
        if response.status_code == 404:
            return None
        return cast(dict[str, Any], self._json(response))

    def update_key(self, access_key_id: str, body: Mapping[str, Any]) -> dict[str, Any]:
        return cast(
            dict[str, Any],
            self._json(
                self._request(
                    "POST",
                    "/v2/UpdateKey",
                    params={"id": access_key_id},
                    json_body=body,
                )
            ),
        )

    def import_key(
        self,
        access_key_id: str,
        secret_access_key: str,
        name: str,
    ) -> dict[str, Any]:
        response = self._request(
            "POST",
            "/v2/ImportKey",
            json_body={
                "accessKeyId": access_key_id,
                "secretAccessKey": secret_access_key,
                "name": name,
            },
            allow=(200, 409),
        )
        if response.status_code == 409:
            info = self.get_key_info(access_key_id)
            if info is None:
                raise BootstrapError(f"Garage reported key {name} exists but cannot read it")
            return info
        return cast(dict[str, Any], self._json(response))

    def create_key(self, name: str) -> dict[str, Any]:
        return cast(
            dict[str, Any],
            self._json(
                self._request(
                    "POST",
                    "/v2/CreateKey",
                    json_body={"name": name, "neverExpires": True},
                )
            ),
        )

    def delete_key(self, access_key_id: str) -> None:
        self._request(
            "POST",
            "/v2/DeleteKey",
            params={"id": access_key_id},
            allow=(200, 404),
        )

    def allow_bucket_key(
        self,
        bucket_id: str,
        access_key_id: str,
        permissions: Mapping[str, bool],
    ) -> None:
        self._request(
            "POST",
            "/v2/AllowBucketKey",
            json_body={
                "bucketId": bucket_id,
                "accessKeyId": access_key_id,
                "permissions": dict(permissions),
            },
        )

    def deny_bucket_key(
        self,
        bucket_id: str,
        access_key_id: str,
        permissions: Mapping[str, bool],
    ) -> None:
        self._request(
            "POST",
            "/v2/DenyBucketKey",
            json_body={
                "bucketId": bucket_id,
                "accessKeyId": access_key_id,
                "permissions": dict(permissions),
            },
        )


def runtime_keys(settings: LakehouseSettings) -> tuple[RuntimeKey, ...]:
    """Return the canonical runtime keys in deterministic order."""
    return tuple(
        RuntimeKey(role, settings.bucket_for(role), settings.scoped_key(role))
        for role in RUNTIME_ROLES
    )


def _redact(
    message: str,
    config: BootstrapConfig,
    *,
    extra_secrets: tuple[str, ...] = (),
) -> str:
    return redact_secrets(
        message,
        config.lakehouse,
        extra_secrets=(
            config.admin.token.get_secret_value(),
            config.admin.rpc_secret.get_secret_value(),
            *extra_secrets,
        ),
    )


def _raise_redacted(message: str) -> NoReturn:
    """Raise a sanitized error without linking the raw exception chain."""
    redacted = BootstrapError(message)
    try:
        raise redacted from None
    finally:
        # ``from None`` hides the context but keeps ``__context__``; clear it
        # so a later cleanup failure cannot re-expose the unredacted message.
        redacted.__context__ = None


def load_config(
    *,
    env_file: Path | None,
    s3_endpoint: str | None,
    capacity: int,
    zone: str,
) -> BootstrapConfig:
    """Load one authoritative env file and validate CLI overrides.

    ``environ={}`` is deliberate: the resolved file, not ambient shell exports,
    supplies every credential. The default file is the shared write path used by
    ``make infra-env``.
    """
    resolved = (env_file or default_write_env_file()).expanduser()
    if not resolved.is_file():
        raise BootstrapError(f"env file not found: {resolved}; run 'make infra-env'")
    if not zone.strip():
        raise BootstrapError("layout zone must not be empty")
    if capacity < 1024:
        raise BootstrapError("layout capacity must be at least 1024 bytes")
    try:
        endpoint = validate_s3_endpoint(s3_endpoint or DEFAULT_S3_ENDPOINT)
    except ValueError as exc:
        raise BootstrapError(str(exc)) from exc
    return BootstrapConfig(
        admin=GarageAdminSettings.from_env(environ={}, env_file=resolved),
        lakehouse=LakehouseSettings.from_env(environ={}, env_file=resolved),
        s3_endpoint=endpoint,
        capacity=capacity,
        zone=zone,
    )


def make_s3_client(
    access_key_id: str,
    secret_access_key: str,
    endpoint_url: str,
    region: str,
) -> Any:
    """Build a path-style boto3 S3 client for the local Garage endpoint."""
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        region_name=region,
        aws_access_key_id=access_key_id,
        aws_secret_access_key=secret_access_key,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )


def wait_for_admin(
    admin: GarageAdminClient,
    *,
    sleep: Sleep,
    attempts: int = ADMIN_ATTEMPTS,
) -> None:
    """Wait for the Admin API to answer, without requiring a layout."""
    for attempt in range(attempts):
        try:
            admin.cluster_status()
            return
        except GarageUnavailable:
            if attempt == attempts - 1:
                raise
            sleep(RETRY_SLEEP_SECONDS)


def _up_node_id(status: Mapping[str, Any]) -> str:
    nodes = status.get("nodes")
    if not isinstance(nodes, list):
        raise BootstrapError("Garage cluster status has no node list")
    for node in nodes:
        if isinstance(node, dict) and node.get("isUp") and isinstance(node.get("id"), str):
            return node["id"]
    raise BootstrapError("no up Garage node found; run 'make infra-up'")


def _role_matches(role: Mapping[str, Any], desired: Mapping[str, Any]) -> bool:
    return (
        role.get("zone") == desired["zone"]
        and list(role.get("tags") or []) == list(desired["tags"])
        and role.get("capacity") == desired["capacity"]
    )


def ensure_layout(
    admin: GarageAdminClient,
    config: BootstrapConfig,
    *,
    sleep: Sleep,
    attempts: int = LAYOUT_ATTEMPTS,
) -> bool:
    """Assign and apply the single-node layout when it is not already current."""
    node_id = _up_node_id(admin.cluster_status())
    layout = admin.cluster_layout()
    desired = {
        "id": node_id,
        "zone": config.zone,
        "tags": [],
        "capacity": config.capacity,
    }
    roles = layout.get("roles") or []
    current = next(
        (role for role in roles if isinstance(role, dict) and role.get("id") == node_id),
        None,
    )
    needs_update = current is None or not _role_matches(current, desired)
    if needs_update:
        admin.update_layout([desired])
        layout = admin.cluster_layout()
    staged = layout.get("stagedRoleChanges") or []
    if not staged:
        if needs_update:
            raise BootstrapError("Garage layout update did not stage any changes")
        version = int(layout.get("version", 0))
        if version > 0:
            # A prior apply may have committed before a crash or restart. Wait
            # for acknowledgement/quorum before touching layout-partitioned keys.
            wait_for_layout(admin, version, sleep=sleep, attempts=attempts)
        return False

    target_version = int(layout.get("version", 0)) + 1
    try:
        admin.apply_layout(target_version)
    except BootstrapError:
        # A lost response may still have committed. Never retry the same version.
        layout = admin.cluster_layout()
        if int(layout.get("version", 0)) != target_version:
            raise
    wait_for_layout(admin, target_version, sleep=sleep, attempts=attempts)
    return True


def wait_for_layout(
    admin: GarageAdminClient,
    version: int,
    *,
    sleep: Sleep,
    attempts: int = LAYOUT_ATTEMPTS,
) -> None:
    """Wait for layout acknowledgement and partition quorum."""
    for attempt in range(attempts):
        history = admin.cluster_layout_history()
        health = admin.cluster_health()
        min_ack = int(history.get("minAck", 0))
        partitions = int(health.get("partitions", 0))
        quorum = int(health.get("partitionsQuorum", 0))
        if (
            min_ack >= version
            and partitions > 0
            and quorum == partitions
            and health.get("status") != "unavailable"
        ):
            return
        if attempt == attempts - 1:
            raise BootstrapError("Garage layout did not become ready")
        sleep(RETRY_SLEEP_SECONDS)


def ensure_buckets(
    admin: GarageAdminClient,
    config: BootstrapConfig,
    report: BootstrapReport,
) -> dict[str, str]:
    """Create the canonical buckets when absent and return their IDs."""
    bucket_ids: dict[str, str] = {}
    for alias in (
        config.lakehouse.buckets.landing,
        config.lakehouse.buckets.warehouse,
        config.lakehouse.buckets.serving,
    ):
        info = admin.get_bucket_info(alias)
        if info is None:
            info = admin.create_bucket(alias)
            report.buckets_created += 1
        bucket_id = info.get("id")
        if not isinstance(bucket_id, str):
            raise BootstrapError(f"Garage bucket {alias} has no id")
        bucket_ids[alias] = bucket_id
    return bucket_ids


def _bucket_permissions(info: Mapping[str, Any], bucket_id: str) -> dict[str, bool]:
    for entry in info.get("buckets") or []:
        if isinstance(entry, dict) and entry.get("id") == bucket_id:
            permissions = entry.get("permissions") or {}
            return {
                "read": bool(permissions.get("read")),
                "write": bool(permissions.get("write")),
                "owner": bool(permissions.get("owner")),
            }
    return {"read": False, "write": False, "owner": False}


def _has_any_permission(permissions: Mapping[str, Any]) -> bool:
    return any(bool(permissions.get(name)) for name in ("read", "write", "owner"))


def _rotation_guidance(name: str) -> str:
    return (
        f"Garage key {name} exists with a different secret. Replace only that key "
        "pair in the env file and rerun, or run "
        "`make infra-env INFRA_ENV_ARGS=--force && make infra-reset "
        "&& make infra-bootstrap-garage` for a full local rotation (this wipes "
        "local volumes)."
    )


def _reconcile_key_permissions(
    admin: GarageAdminClient,
    runtime_key: RuntimeKey,
    bucket_id: str,
    report: BootstrapReport,
) -> None:
    info = admin.get_key_info(runtime_key.key.access_key_id)
    if info is None:
        raise BootstrapError(f"Garage key {runtime_key.name} disappeared during reconciliation")
    changed = False
    for entry in info.get("buckets") or []:
        if not isinstance(entry, dict):
            continue
        entry_id = entry.get("id")
        permissions = entry.get("permissions") or {}
        if not isinstance(entry_id, str) or entry_id == bucket_id:
            continue
        if _has_any_permission(permissions):
            admin.deny_bucket_key(
                entry_id,
                runtime_key.key.access_key_id,
                {"read": True, "write": True, "owner": True},
            )
            changed = True

    expected = _bucket_permissions(info, bucket_id)
    if expected["owner"]:
        admin.deny_bucket_key(
            bucket_id,
            runtime_key.key.access_key_id,
            {"owner": True},
        )
        changed = True
    if not expected["read"] or not expected["write"]:
        admin.allow_bucket_key(
            bucket_id,
            runtime_key.key.access_key_id,
            {"read": True, "write": True, "owner": False},
        )
        changed = True

    key_permissions = info.get("permissions") or {}
    if bool(key_permissions.get("createBucket")):
        admin.update_key(
            runtime_key.key.access_key_id,
            {"deny": {"createBucket": True}},
        )
        changed = True
    if changed:
        report.permissions_reconciled += 1

    verified = admin.get_key_info(runtime_key.key.access_key_id)
    if verified is None:
        raise BootstrapError(f"Garage key {runtime_key.name} disappeared during verification")
    verified_permissions = _bucket_permissions(verified, bucket_id)
    if verified_permissions != {"read": True, "write": True, "owner": False}:
        raise BootstrapError(f"Garage key {runtime_key.name} permissions did not converge")
    for entry in verified.get("buckets") or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("id") != bucket_id and _has_any_permission(entry.get("permissions") or {}):
            raise BootstrapError(f"Garage key {runtime_key.name} retains extra bucket access")
    verified_key_permissions = verified.get("permissions") or {}
    if bool(verified_key_permissions.get("createBucket")):
        raise BootstrapError(f"Garage key {runtime_key.name} retains createBucket")


def reconcile_runtime_keys(
    admin: GarageAdminClient,
    config: BootstrapConfig,
    bucket_ids: Mapping[str, str],
    report: BootstrapReport,
) -> None:
    """Import/verify new keys before pruning old same-named keys."""
    expected = runtime_keys(config.lakehouse)
    expected_ids = {runtime_key.key.access_key_id for runtime_key in expected}

    for runtime_key in expected:
        access_key_id = runtime_key.key.access_key_id
        info = admin.get_key_info(access_key_id, show_secret=True)
        if info is None:
            admin.import_key(
                access_key_id,
                runtime_key.key.secret_access_key.get_secret_value(),
                runtime_key.name,
            )
            report.keys_imported += 1
            info = admin.get_key_info(access_key_id, show_secret=True)
            if info is None:
                raise BootstrapError(f"Garage key {runtime_key.name} was not imported")
        secret = info.get("secretAccessKey")
        if not isinstance(secret, str) or not secret:
            raise BootstrapError(
                f"Garage GetKeyInfo did not return secretAccessKey for {runtime_key.name}"
            )
        if not secrets.compare_digest(
            secret,
            runtime_key.key.secret_access_key.get_secret_value(),
        ):
            raise BootstrapError(_rotation_guidance(runtime_key.name))
        if info.get("name") != runtime_key.name:
            admin.update_key(access_key_id, {"name": runtime_key.name})
        _reconcile_key_permissions(
            admin,
            runtime_key,
            bucket_ids[runtime_key.bucket],
            report,
        )

    canonical_names = {runtime_key.name for runtime_key in expected}
    for key in admin.list_keys():
        key_id = key.get("id")
        name = key.get("name")
        if not isinstance(key_id, str) or key_id in expected_ids:
            continue
        if name in canonical_names:
            admin.delete_key(key_id)
            report.keys_pruned += 1

    remaining_ids = {key.get("id") for key in admin.list_keys() if isinstance(key.get("id"), str)}
    if remaining_ids != expected_ids:
        extra = sorted(remaining_ids - expected_ids)
        missing = sorted(expected_ids - remaining_ids)
        raise BootstrapError(f"unexpected Garage key set; extra={extra}, missing={missing}")


def sweep_ephemeral_keys(admin: GarageAdminClient) -> int:
    """Delete every key named ``bootstrap_lifecycle`` and return the count."""
    deleted = 0
    for key in admin.list_keys():
        if key.get("name") != BOOTSTRAP_KEY_NAME:
            continue
        key_id = key.get("id")
        if isinstance(key_id, str):
            admin.delete_key(key_id)
            deleted += 1
    return deleted


def _retry_cleanup(operation: Callable[[], Any], sleep: Sleep) -> None:
    try:
        operation()
    except BootstrapError:
        sleep(RETRY_SLEEP_SECONDS)
        operation()


def _cleanup_ephemeral(
    admin: GarageAdminClient,
    created_key_id: str | None,
    sleep: Sleep,
) -> None:
    """Delete the known ephemeral key and sweep by name as the backstop.

    A failed direct delete is not fatal when the name sweep succeeds; if both
    fail, report the stranded key IDs (never the secret).
    """
    if created_key_id is not None:
        with contextlib.suppress(BootstrapError):
            _retry_cleanup(lambda: admin.delete_key(created_key_id), sleep)
    try:
        _retry_cleanup(lambda: sweep_ephemeral_keys(admin), sleep)
    except BootstrapError as exc:
        stranded: list[str] = []
        try:
            stranded = [
                str(key.get("id"))
                for key in admin.list_keys()
                if key.get("name") == BOOTSTRAP_KEY_NAME
            ]
        except BootstrapError:
            if created_key_id is not None:
                stranded = [created_key_id]
        raise BootstrapError(f"failed to delete bootstrap_lifecycle key(s): {stranded}") from exc


def _lifecycle_rules(info: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    if not info:
        return []
    rules = info.get("lifecycleRules")
    if rules is None:
        return []
    if isinstance(rules, dict):
        rules = rules.get("Rules") or rules.get("rules") or []
    if not isinstance(rules, list):
        return []
    return [cast(dict[str, Any], rule) for rule in rules if isinstance(rule, dict)]


def _is_empty_filter(filter_value: Any) -> bool:
    """Return whether a lifecycle filter imposes no object constraint."""
    if filter_value is None:
        return True
    if not isinstance(filter_value, Mapping):
        return False
    return all(value in (None, "", {}, []) for value in filter_value.values())


def _landing_rule_matches(rule: Mapping[str, Any]) -> bool:
    expiration = rule.get("Expiration")
    if isinstance(expiration, Mapping):
        days = expiration.get("Days")
        expiration_date = expiration.get("Date")
        delete_marker = expiration.get("ExpiredObjectDeleteMarker")
    else:
        days = None
        expiration_date = None
        delete_marker = None
    return (
        rule.get("Status") == "Enabled"
        and days == LANDING_LIFECYCLE_DAYS
        and expiration_date in (None, "")
        and delete_marker in (None, False)
        and rule.get("AbortIncompleteMultipartUpload") in (None, {})
        and rule.get("Prefix") in (None, "")
        and _is_empty_filter(rule.get("Filter"))
    )


def _lifecycle_state_matches(
    admin: GarageAdminClient,
    settings: LakehouseSettings,
) -> bool:
    landing_rules = _lifecycle_rules(admin.get_bucket_info(settings.buckets.landing))
    if len(landing_rules) != 1 or not _landing_rule_matches(landing_rules[0]):
        return False
    for alias in (settings.buckets.warehouse, settings.buckets.serving):
        if _lifecycle_rules(admin.get_bucket_info(alias)):
            return False
    return True


def _buckets_needing_lifecycle_mutation(
    admin: GarageAdminClient,
    settings: LakehouseSettings,
) -> tuple[str, ...]:
    needed: list[str] = []
    landing_rules = _lifecycle_rules(admin.get_bucket_info(settings.buckets.landing))
    if len(landing_rules) != 1 or not _landing_rule_matches(landing_rules[0]):
        needed.append(settings.buckets.landing)
    for alias in (settings.buckets.warehouse, settings.buckets.serving):
        if _lifecycle_rules(admin.get_bucket_info(alias)):
            needed.append(alias)
    return tuple(needed)


def _client_error_code(exc: ClientError) -> str:
    error = exc.response.get("Error") or {}
    return error.get("Code", "")


def _apply_lifecycle(
    s3: Any,
    settings: LakehouseSettings,
    needed: Sequence[str],
) -> int:
    if settings.buckets.landing in needed:
        s3.put_bucket_lifecycle_configuration(
            Bucket=settings.buckets.landing,
            LifecycleConfiguration={
                "Rules": [
                    {
                        "ID": LANDING_LIFECYCLE_ID,
                        "Status": "Enabled",
                        "Filter": {"Prefix": ""},
                        "Expiration": {"Days": LANDING_LIFECYCLE_DAYS},
                    }
                ]
            },
        )
    cleared = 0
    for alias in (settings.buckets.warehouse, settings.buckets.serving):
        if alias not in needed:
            continue
        try:
            s3.get_bucket_lifecycle_configuration(Bucket=alias)
        except ClientError as exc:
            if _client_error_code(exc) == "NoSuchLifecycleConfiguration":
                continue
            raise
        s3.delete_bucket_lifecycle(Bucket=alias)
        cleared += 1
    return cleared


def _verify_lifecycle(
    s3: Any,
    settings: LakehouseSettings,
    needed: Sequence[str],
) -> None:
    if settings.buckets.landing in needed:
        landing = s3.get_bucket_lifecycle_configuration(Bucket=settings.buckets.landing)
        rules = landing.get("Rules") or []
        if len(rules) != 1 or not _landing_rule_matches(rules[0]):
            raise BootstrapError("Garage landing lifecycle rule did not converge")
    for alias in (settings.buckets.warehouse, settings.buckets.serving):
        if alias not in needed:
            continue
        try:
            s3.get_bucket_lifecycle_configuration(Bucket=alias)
        except ClientError as exc:
            if _client_error_code(exc) == "NoSuchLifecycleConfiguration":
                continue
            raise
        raise BootstrapError(f"Garage bucket {alias} still has a lifecycle rule")


def ensure_lifecycle(
    admin: GarageAdminClient,
    config: BootstrapConfig,
    bucket_ids: Mapping[str, str],
    report: BootstrapReport,
    *,
    s3_client_factory: S3ClientFactory,
    sleep: Sleep,
) -> None:
    """Converge lifecycle state, creating the ephemeral key only when needed."""
    needed = _buckets_needing_lifecycle_mutation(admin, config.lakehouse)
    if not needed:
        report.lifecycle_noop = True
        return
    created_key_id: str | None = None
    ephemeral_secret: str | None = None
    try:
        try:
            created = admin.create_key(BOOTSTRAP_KEY_NAME)
            key_id = created.get("accessKeyId")
            secret = created.get("secretAccessKey")
            if not isinstance(key_id, str) or not isinstance(secret, str):
                raise BootstrapError(
                    "Garage CreateKey response is missing accessKeyId or secretAccessKey"
                )
            created_key_id = key_id
            ephemeral_secret = secret
            for alias in needed:
                admin.allow_bucket_key(
                    bucket_ids[alias],
                    created_key_id,
                    {"read": True, "write": True, "owner": True},
                )
            try:
                s3 = s3_client_factory(
                    created_key_id,
                    secret,
                    config.s3_endpoint,
                    config.lakehouse.s3_region,
                )
            except BootstrapError:
                raise
            except Exception as exc:
                detail = _redact(str(exc), config, extra_secrets=(secret,)).strip()
                message = f"failed to create Garage lifecycle S3 client: {type(exc).__name__}"
                if detail:
                    message = f"{message}: {detail}"
                _raise_redacted(message)
            try:
                report.lifecycle_cleared = _apply_lifecycle(s3, config.lakehouse, needed)
                _verify_lifecycle(s3, config.lakehouse, needed)
            except BootstrapError:
                raise
            except Exception as exc:
                message = _redact(str(exc), config, extra_secrets=(secret,))
                if message != str(exc):
                    _raise_redacted(
                        f"Garage lifecycle update failed: {type(exc).__name__}: {message}"
                    )
                _raise_redacted(f"Garage lifecycle update failed: {type(exc).__name__}")
            finally:
                close = getattr(s3, "close", None)
                if callable(close):
                    close()
            if not _lifecycle_state_matches(admin, config.lakehouse):
                raise BootstrapError("Garage lifecycle state did not converge")
            report.lifecycle_updated = True
        except BootstrapError as exc:
            message = _redact(
                str(exc),
                config,
                extra_secrets=(ephemeral_secret,) if ephemeral_secret is not None else (),
            )
            if message != str(exc):
                _raise_redacted(message)
            raise
        finally:
            _cleanup_ephemeral(admin, created_key_id, sleep)
            report.ephemeral_key_deleted = True
    except BootstrapError as exc:
        message = _redact(
            str(exc),
            config,
            extra_secrets=(ephemeral_secret,) if ephemeral_secret is not None else (),
        )
        if message != str(exc):
            _raise_redacted(message)
        raise


def _final_verify(
    admin: GarageAdminClient,
    config: BootstrapConfig,
) -> None:
    if any(key.get("name") == BOOTSTRAP_KEY_NAME for key in admin.list_keys()):
        raise BootstrapError("bootstrap_lifecycle key remains after cleanup")
    expected_ids = {runtime_key.key.access_key_id for runtime_key in runtime_keys(config.lakehouse)}
    actual_ids = {key.get("id") for key in admin.list_keys() if isinstance(key.get("id"), str)}
    if actual_ids != expected_ids:
        raise BootstrapError("Garage runtime key set did not converge")
    if not _lifecycle_state_matches(admin, config.lakehouse):
        raise BootstrapError("Garage lifecycle state did not converge")
    for alias in (
        config.lakehouse.buckets.landing,
        config.lakehouse.buckets.warehouse,
        config.lakehouse.buckets.serving,
    ):
        if admin.get_bucket_info(alias) is None:
            raise BootstrapError(f"Garage bucket {alias} is missing")


def run_bootstrap(
    config: BootstrapConfig,
    *,
    admin_client: GarageAdminClient | None = None,
    s3_client_factory: S3ClientFactory = make_s3_client,
    sleep: Sleep = time.sleep,
    layout_attempts: int = LAYOUT_ATTEMPTS,
) -> BootstrapReport:
    """Converge Garage to the Phase 1 contract and return a secret-free report."""
    admin = admin_client or GarageAdminClient(
        config.admin.url,
        config.admin.token.get_secret_value(),
    )
    owns_client = admin_client is None
    report = BootstrapReport()
    try:
        wait_for_admin(admin, sleep=sleep)
        report.layout_applied = ensure_layout(
            admin,
            config,
            sleep=sleep,
            attempts=layout_attempts,
        )
        # Keys live in layout-partitioned metadata; sweep only after the layout
        # is ready, and before the unknown-key gate can reject a stranded key.
        _cleanup_ephemeral(admin, None, sleep)
        bucket_ids = ensure_buckets(admin, config, report)
        reconcile_runtime_keys(admin, config, bucket_ids, report)
        ensure_lifecycle(
            admin,
            config,
            bucket_ids,
            report,
            s3_client_factory=s3_client_factory,
            sleep=sleep,
        )
        _final_verify(admin, config)
        return report
    except BootstrapError as exc:
        message = _redact(str(exc), config)
        if message != str(exc):
            _raise_redacted(message)
        raise
    finally:
        if owns_client:
            admin.close()


def _summary(report: BootstrapReport) -> str:
    return (
        "garage-bootstrap: "
        f"layout={'applied' if report.layout_applied else 'current'}, "
        f"buckets_created={report.buckets_created}, "
        f"keys_imported={report.keys_imported}, keys_pruned={report.keys_pruned}, "
        f"permissions_reconciled={report.permissions_reconciled}, "
        f"lifecycle={'noop' if report.lifecycle_noop else 'updated'}, "
        f"ephemeral_deleted={report.ephemeral_key_deleted}"
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the Garage bootstrap CLI.

    The env file is authoritative; missing or invalid settings fail closed with
    a sanitized message. A successful run exits 0 and prints a secret-free
    summary; failures exit 1 without a traceback.
    """
    parser = argparse.ArgumentParser(
        description="Idempotently configure the local Garage cluster.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Shared env file (default: the write path used by make infra-env).",
    )
    parser.add_argument(
        "--s3-endpoint",
        default=None,
        help=f"Local S3 endpoint (default: {DEFAULT_S3_ENDPOINT}).",
    )
    parser.add_argument(
        "--capacity",
        type=int,
        default=DEFAULT_LAYOUT_CAPACITY,
        help="Single-node layout capacity in bytes.",
    )
    parser.add_argument(
        "--zone",
        default=DEFAULT_LAYOUT_ZONE,
        help="Single-node layout zone.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="Layout readiness retry budget in seconds.",
    )
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        print("error: --timeout must be positive", file=sys.stderr)
        return 1

    try:
        config = load_config(
            env_file=args.env_file,
            s3_endpoint=args.s3_endpoint,
            capacity=args.capacity,
            zone=args.zone,
        )
        report = run_bootstrap(
            config,
            layout_attempts=max(1, int(args.timeout / RETRY_SLEEP_SECONDS)),
        )
    except (BootstrapError, ValidationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(_summary(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
