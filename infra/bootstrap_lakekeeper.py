"""Idempotent Lakekeeper bootstrap and ``warehouse`` catalog registration.

The module talks to the Lakekeeper Management API v1. It is host-only tooling:
``make infra-bootstrap-lakekeeper`` passes the shared env file explicitly, and
no secret is written to disk or printed.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, cast
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

from canadian_buildings.env_file import default_write_env_file
from canadian_buildings.lakehouse.settings import LakehouseSettings

DEFAULT_LAKEKEEPER_URL: Final = "http://127.0.0.1:8181"
DEFAULT_TIMEOUT_SECONDS: Final = 60.0
RETRY_SLEEP_SECONDS: Final = 1.0
READINESS_ATTEMPTS: Final = 60
CATALOG_PATH: Final = "/catalog"
STORAGE_TYPE: Final = "s3"
STORAGE_FLAVOR: Final = "s3-compat"
ACCESS_KEY_CREDENTIAL_TYPE: Final = "access-key"
HARD_DELETE_TYPE: Final = "hard"
LOOPBACK_HOSTS: Final = frozenset({"127.0.0.1", "localhost"})
S3_LOCAL_HOST: Final = "s3.local"

Sleep = Callable[[float], None]


class BootstrapError(RuntimeError):
    """A sanitized bootstrap failure safe to print."""


class LakekeeperUnavailable(BootstrapError):
    """The Lakekeeper Management API could not be reached."""


@dataclass(frozen=True)
class BootstrapConfig:
    """Resolved inputs for one bootstrap run."""

    lakehouse: LakehouseSettings
    management_url: str


@dataclass
class BootstrapReport:
    """Secret-free summary of one bootstrap run."""

    bootstrap_applied: bool = False
    warehouse_created: bool = False
    storage_updated: bool = False
    credential_synced: bool = False

    @property
    def mutations(self) -> int:
        """Return the number of mutating Management API calls."""
        return sum(
            (
                self.bootstrap_applied,
                self.warehouse_created,
                self.storage_updated,
                # /storage already carries the credential, so an explicit sync
                # flag is satisfied by that single mutation.
                self.credential_synced and not self.storage_updated,
            )
        )


class LakekeeperClient:
    """Minimal Lakekeeper Management API v1 client with sanitized failures."""

    def __init__(
        self,
        base_url: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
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
        params: httpx.QueryParams | None = None,
        headers: Mapping[str, str] | None = None,
        json_body: Mapping[str, Any] | None = None,
        allow: tuple[int, ...] = (200,),
    ) -> httpx.Response:
        try:
            response = self._client.request(
                method,
                path,
                params=params,
                headers=headers,
                json=json_body,
            )
        except httpx.HTTPError as exc:
            raise LakekeeperUnavailable(
                f"Lakekeeper management {method} {path} failed: {type(exc).__name__}"
            ) from exc
        if response.status_code not in allow:
            raise BootstrapError(self._error_message(method, path, response))
        return response

    @staticmethod
    def _error_message(method: str, path: str, response: httpx.Response) -> str:
        payload: Any = None
        try:
            payload = response.json()
        except ValueError:
            payload = None
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict):
            code = error.get("code", response.status_code)
            error_type = str(error.get("type", "")).strip()
            message = str(error.get("message", "")).strip()
        else:
            code = response.status_code
            error_type = ""
            message = ""
        detail = " ".join(part for part in (error_type, message) if part)
        if not detail:
            detail = response.reason_phrase or "request failed"
        return (
            f"Lakekeeper management {method} {path} failed with "
            f"{response.status_code} ({code}): {detail}"
        )

    @staticmethod
    def _json(response: httpx.Response) -> Any:
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise BootstrapError("Lakekeeper management returned malformed JSON") from exc

    def info(self) -> dict[str, Any]:
        payload = self._json(self._request("GET", "/management/v1/info"))
        if not isinstance(payload, dict):
            raise BootstrapError("Lakekeeper info response is not an object")
        return cast(dict[str, Any], payload)

    def bootstrap(self) -> None:
        self._request(
            "POST",
            "/management/v1/bootstrap",
            json_body={"accept-terms-of-use": True},
            allow=(200, 204),
        )

    def list_warehouses(self, project_id: str) -> list[dict[str, Any]]:
        payload = self._json(
            self._request(
                "GET",
                "/management/v1/warehouse",
                params=httpx.QueryParams(
                    [
                        ("warehouseStatus", "active"),
                        ("warehouseStatus", "inactive"),
                    ]
                ),
                headers={"x-project-id": project_id},
            )
        )
        if not isinstance(payload, dict):
            raise BootstrapError("Lakekeeper warehouse list is not an object")
        warehouses = payload.get("warehouses")
        if not isinstance(warehouses, list):
            raise BootstrapError("Lakekeeper warehouse list has no warehouses array")
        return [cast(dict[str, Any], item) for item in warehouses if isinstance(item, dict)]

    def create_warehouse(
        self,
        payload: Mapping[str, Any],
        project_id: str,
    ) -> None:
        self._request(
            "POST",
            "/management/v1/warehouse",
            headers={"x-project-id": project_id},
            json_body=payload,
            allow=(200, 201),
        )

    def update_storage(self, warehouse_id: str, payload: Mapping[str, Any]) -> None:
        self._request(
            "POST",
            f"/management/v1/warehouse/{warehouse_id}/storage",
            json_body=payload,
            allow=(200, 204),
        )

    def update_credential(self, warehouse_id: str, payload: Mapping[str, Any]) -> None:
        self._request(
            "POST",
            f"/management/v1/warehouse/{warehouse_id}/storage-credential",
            json_body=payload,
            allow=(200, 204),
        )


def _validate_lakekeeper_url(value: str) -> str:
    """Return a normalized loopback management URL or raise ``BootstrapError``."""
    try:
        parsed = urlsplit(value.strip())
    except ValueError as exc:
        raise BootstrapError("lakekeeper_url is not a valid URL") from exc
    if parsed.scheme != "http" or parsed.hostname not in LOOPBACK_HOSTS:
        raise BootstrapError("lakekeeper_url must be an http loopback URL")
    try:
        port = parsed.port
    except ValueError as exc:
        raise BootstrapError("lakekeeper_url must include a valid port") from exc
    if port is None:
        raise BootstrapError("lakekeeper_url must include a port")
    if (
        parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise BootstrapError("lakekeeper_url must not include a path, query, or credentials")
    return f"{parsed.scheme}://{parsed.netloc}"


def _management_url_from_catalog(catalog_uri: str) -> str:
    parsed = urlsplit(catalog_uri)
    if parsed.path.rstrip("/") != CATALOG_PATH:
        raise BootstrapError("catalog.uri must end in /catalog; run 'make infra-env'")
    return f"{parsed.scheme}://{parsed.netloc}"


def load_config(
    *,
    env_file: Path | None,
    lakekeeper_url: str | None,
) -> BootstrapConfig:
    """Load one authoritative env file and resolve the management URL.

    ``environ={}`` is deliberate: the resolved file, not ambient shell exports,
    supplies every runtime value. Only ``LakehouseSettings`` is loaded, so
    admin, Postgres, and encryption secrets are never read.
    """
    resolved = (env_file or default_write_env_file()).expanduser()
    if not resolved.is_file():
        raise BootstrapError(f"env file not found: {resolved}; run 'make infra-env'")
    lakehouse = LakehouseSettings.from_env(environ={}, env_file=resolved)
    if urlsplit(lakehouse.s3_endpoint).hostname != S3_LOCAL_HOST:
        raise BootstrapError(
            "LAKEHOUSE_S3_ENDPOINT must use s3.local for the Lakekeeper warehouse "
            "profile; run 'make infra-env'"
        )
    derived_management_url = _validate_lakekeeper_url(
        _management_url_from_catalog(lakehouse.catalog.uri)
    )
    management_url = (
        _validate_lakekeeper_url(lakekeeper_url)
        if lakekeeper_url is not None
        else derived_management_url
    )
    return BootstrapConfig(lakehouse=lakehouse, management_url=management_url)


def storage_profile(settings: LakehouseSettings) -> dict[str, Any]:
    """Return the desired Garage S3 storage profile for Lakekeeper."""
    return {
        "type": STORAGE_TYPE,
        "flavor": STORAGE_FLAVOR,
        "bucket": settings.buckets.warehouse,
        "region": settings.s3_region,
        "endpoint": settings.s3_endpoint,
        "path-style-access": True,
        "sts-enabled": False,
        "remote-signing-enabled": False,
    }


def storage_credential(settings: LakehouseSettings) -> dict[str, str]:
    """Return the desired S3 access-key credential without logging it."""
    return {
        "type": STORAGE_TYPE,
        "credential-type": ACCESS_KEY_CREDENTIAL_TYPE,
        "aws-access-key-id": settings.warehouse_rw.access_key_id,
        "aws-secret-access-key": settings.warehouse_rw.secret_access_key.get_secret_value(),
    }


def create_payload(settings: LakehouseSettings) -> dict[str, Any]:
    """Return the v0.15.2 warehouse creation payload."""
    return {
        "warehouse-name": settings.catalog.warehouse,
        "storage-profile": storage_profile(settings),
        "storage-credential": storage_credential(settings),
        "delete-profile": {"type": HARD_DELETE_TYPE},
    }


def storage_update_payload(settings: LakehouseSettings) -> dict[str, Any]:
    """Return the storage update payload.

    Lakekeeper removes the stored credential when ``storage-credential`` is
    omitted, so every profile update must resend the runtime key.
    """
    return {
        "storage-profile": storage_profile(settings),
        "storage-credential": storage_credential(settings),
    }


def credential_update_payload(settings: LakehouseSettings) -> dict[str, Any]:
    """Return the in-place storage-credential rotation payload."""
    return {"new-storage-credential": storage_credential(settings)}


def _normalize_endpoint(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip().rstrip("/")


def _normalize_key_prefix(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        return str(value)
    text = value.strip()
    if text in {"", "/"}:
        return ""
    return text.rstrip("/")


def _normalize_bool(value: Any, *, default: bool) -> bool:
    if value is None:
        return default
    return bool(value)


def _immutable_drift(
    profile: Mapping[str, Any],
    settings: LakehouseSettings,
) -> tuple[str, ...]:
    drift: list[str] = []
    if profile.get("bucket") != settings.buckets.warehouse:
        drift.append("bucket")
    if str(profile.get("region", "")).strip() != settings.s3_region:
        drift.append("region")
    if _normalize_key_prefix(profile.get("key-prefix")):
        drift.append("key-prefix")
    return tuple(drift)


def _mutable_drift(
    profile: Mapping[str, Any],
    settings: LakehouseSettings,
) -> tuple[str, ...]:
    """Compare only the explicit mutable profile contract fields.

    Lakekeeper omits defaults such as ``remote-signing-enabled: true`` and
    returns extra keys, so comparing the whole server dict would be noisy and
    could hide drift.
    """
    drift: list[str] = []
    if _normalize_endpoint(profile.get("endpoint")) != _normalize_endpoint(settings.s3_endpoint):
        drift.append("endpoint")
    if profile.get("flavor") != STORAGE_FLAVOR:
        drift.append("flavor")
    if not _normalize_bool(profile.get("path-style-access"), default=False):
        drift.append("path-style-access")
    if _normalize_bool(profile.get("sts-enabled"), default=False):
        drift.append("sts-enabled")
    if _normalize_bool(profile.get("remote-signing-enabled"), default=True):
        drift.append("remote-signing-enabled")
    return tuple(drift)


def _warehouse_id(warehouse: Mapping[str, Any]) -> str:
    for key in ("warehouse-id", "id"):
        value = warehouse.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    raise BootstrapError("warehouse has no warehouse-id")


def _warehouse_profile(warehouse: Mapping[str, Any]) -> dict[str, Any]:
    profile = warehouse.get("storage-profile")
    if not isinstance(profile, dict):
        raise BootstrapError("warehouse has no storage-profile object")
    return cast(dict[str, Any], profile)


def _delete_profile_is_hard(warehouse: Mapping[str, Any]) -> bool:
    delete_profile = warehouse.get("delete-profile")
    return isinstance(delete_profile, dict) and delete_profile.get("type") == HARD_DELETE_TYPE


def _find_warehouse(
    warehouses: Sequence[Mapping[str, Any]],
    name: str,
) -> Mapping[str, Any] | None:
    matches = [
        warehouse
        for warehouse in warehouses
        if isinstance(warehouse.get("name"), str)
        and cast(str, warehouse["name"]).lower() == name.lower()
    ]
    if len(matches) > 1:
        raise BootstrapError(
            f"multiple warehouses match {name!r} case-insensitively; "
            "run 'make infra-reset' for a clean local catalog"
        )
    if not matches:
        return None
    warehouse = matches[0]
    if warehouse.get("name") != name:
        raise BootstrapError(
            f"case-insensitive warehouse name collision: expected {name!r}, found "
            f"{warehouse.get('name')!r}; run 'make infra-reset'"
        )
    return warehouse


def _bootstrapped(info: Mapping[str, Any]) -> bool:
    value = info.get("bootstrapped")
    if not isinstance(value, bool):
        raise BootstrapError("Lakekeeper info response is missing a boolean 'bootstrapped'")
    return value


def _project_id(info: Mapping[str, Any]) -> str:
    value = info.get("default-project-id")
    if not isinstance(value, str) or not value.strip():
        raise BootstrapError(
            "Lakekeeper info response has no default-project-id; "
            "enable the default project before bootstrapping"
        )
    return value.strip()


def wait_for_ready(
    client: LakekeeperClient,
    *,
    sleep: Sleep,
    attempts: int = READINESS_ATTEMPTS,
) -> dict[str, Any]:
    """Wait for the Management API to answer, bounded by ``attempts``."""
    if attempts < 1:
        raise BootstrapError("readiness attempts must be positive")
    for attempt in range(attempts):
        try:
            return client.info()
        except LakekeeperUnavailable:
            if attempt == attempts - 1:
                raise
            sleep(RETRY_SLEEP_SECONDS)
    raise BootstrapError("Lakekeeper did not become ready")


def _redact_secret(message: str, settings: LakehouseSettings) -> str:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()
    if not secret:
        return message
    return message.replace(secret, "***")


def _reconcile_warehouse(
    client: LakekeeperClient,
    settings: LakehouseSettings,
    warehouse: Mapping[str, Any],
    report: BootstrapReport,
    *,
    sync_credential: bool,
) -> None:
    name = settings.catalog.warehouse
    status = warehouse.get("status")
    if status != "active":
        raise BootstrapError(f"warehouse {name!r} status is {status!r}; expected 'active'")
    profile = _warehouse_profile(warehouse)
    if profile.get("type") != STORAGE_TYPE:
        raise BootstrapError(
            f"warehouse {name!r} storage type is {profile.get('type')!r}; expected {STORAGE_TYPE!r}"
        )
    if not _delete_profile_is_hard(warehouse):
        raise BootstrapError(f"warehouse {name!r} delete profile is not {HARD_DELETE_TYPE!r}")

    immutable = _immutable_drift(profile, settings)
    if immutable:
        raise BootstrapError(
            f"warehouse {name!r} has immutable storage drift: {', '.join(immutable)}; "
            "run 'make infra-reset' to rebuild the local catalog"
        )

    warehouse_id = _warehouse_id(warehouse)
    mutable = _mutable_drift(profile, settings)
    if mutable:
        try:
            client.update_storage(warehouse_id, storage_update_payload(settings))
        except BootstrapError as exc:
            raise BootstrapError(
                f"{exc}; if warehouse_rw was rotated, run 'make infra-bootstrap-garage' "
                "first (or 'make infra-bootstrap') so Garage imports the new key, "
                "then retry"
            ) from exc
        report.storage_updated = True
        # /storage carries the credential, so the explicit rotation flag is
        # satisfied by the same mutation.
        if sync_credential:
            report.credential_synced = True
        return

    if sync_credential:
        client.update_credential(warehouse_id, credential_update_payload(settings))
        report.credential_synced = True


def _final_verify(
    client: LakekeeperClient,
    settings: LakehouseSettings,
    project_id: str,
) -> None:
    name = settings.catalog.warehouse
    info = client.info()
    if not _bootstrapped(info):
        raise BootstrapError("Lakekeeper is not bootstrapped after reconciliation")
    warehouse = _find_warehouse(
        client.list_warehouses(project_id),
        name,
    )
    if warehouse is None:
        raise BootstrapError(f"warehouse {name!r} is missing after reconciliation")
    if warehouse.get("status") != "active":
        raise BootstrapError(f"warehouse {name!r} is not active after reconciliation")
    profile = _warehouse_profile(warehouse)
    if profile.get("type") != STORAGE_TYPE:
        raise BootstrapError(
            f"warehouse {name!r} storage type is {profile.get('type')!r}; expected {STORAGE_TYPE!r}"
        )
    if not _delete_profile_is_hard(warehouse):
        raise BootstrapError(f"warehouse {name!r} delete profile is not {HARD_DELETE_TYPE!r}")
    immutable = _immutable_drift(profile, settings)
    if immutable:
        raise BootstrapError(
            f"warehouse {name!r} immutable drift did not converge: {', '.join(immutable)}"
        )
    mutable = _mutable_drift(profile, settings)
    if mutable:
        raise BootstrapError(
            f"warehouse {name!r} mutable drift did not converge: {', '.join(mutable)}"
        )


def run_bootstrap(
    config: BootstrapConfig,
    *,
    client: LakekeeperClient | None = None,
    sleep: Sleep = time.sleep,
    attempts: int = READINESS_ATTEMPTS,
    sync_credential: bool = False,
) -> BootstrapReport:
    """Converge Lakekeeper to the Phase 1 contract and return a secret-free report."""
    admin = client
    owns_client = admin is None
    if admin is None:
        admin = LakekeeperClient(config.management_url)
    report = BootstrapReport()
    try:
        info = wait_for_ready(admin, sleep=sleep, attempts=attempts)
        if not _bootstrapped(info):
            admin.bootstrap()
            report.bootstrap_applied = True
            info = admin.info()
            if not _bootstrapped(info):
                raise BootstrapError("Lakekeeper did not report bootstrapped after bootstrap")
        project_id = _project_id(info)
        warehouse = _find_warehouse(
            admin.list_warehouses(project_id),
            config.lakehouse.catalog.warehouse,
        )
        if warehouse is None:
            admin.create_warehouse(create_payload(config.lakehouse), project_id)
            report.warehouse_created = True
        else:
            _reconcile_warehouse(
                admin,
                config.lakehouse,
                warehouse,
                report,
                sync_credential=sync_credential,
            )
        _final_verify(admin, config.lakehouse, project_id)
        return report
    except BootstrapError as exc:
        message = _redact_secret(str(exc), config.lakehouse)
        if message != str(exc):
            raise BootstrapError(message) from None
        raise
    finally:
        if owns_client:
            admin.close()


def _summary(report: BootstrapReport) -> str:
    return (
        "lakekeeper-bootstrap: "
        f"bootstrap={'applied' if report.bootstrap_applied else 'current'}, "
        f"warehouse={'created' if report.warehouse_created else 'current'}, "
        f"storage={'updated' if report.storage_updated else 'current'}, "
        f"credential={'synced' if report.credential_synced else 'current'}, "
        f"mutations={report.mutations}"
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the Lakekeeper bootstrap CLI.

    The env file is authoritative; missing or invalid settings fail closed with
    a sanitized message. A successful run exits 0 and prints a secret-free
    summary; failures exit 1 without a traceback.
    """
    parser = argparse.ArgumentParser(
        description="Idempotently bootstrap Lakekeeper and register the warehouse catalog.",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Shared env file (default: the write path used by make infra-env).",
    )
    parser.add_argument(
        "--lakekeeper-url",
        default=None,
        help=(
            "Lakekeeper management URL (default: derived from catalog.uri, "
            f"normally {DEFAULT_LAKEKEEPER_URL})."
        ),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="Readiness retry budget in seconds.",
    )
    parser.add_argument(
        "--sync-credential",
        action="store_true",
        help="Rotate the stored warehouse_rw credential in place.",
    )
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        print("error: --timeout must be positive", file=sys.stderr)
        return 1

    try:
        config = load_config(
            env_file=args.env_file,
            lakekeeper_url=args.lakekeeper_url,
        )
        report = run_bootstrap(
            config,
            attempts=max(1, int(args.timeout / RETRY_SLEEP_SECONDS)),
            sync_credential=args.sync_credential,
        )
    except (BootstrapError, ValidationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(_summary(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
