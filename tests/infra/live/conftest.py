"""Shared fixtures for the live Phase 1 infrastructure contract."""

from __future__ import annotations

import ipaddress
import os
import socket
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Protocol

import pytest

from canadian_buildings.env_file import ENV_FILE_ENV
from canadian_buildings.lakehouse.settings import LakehouseSettings
from canadian_buildings.streaming.settings import StreamingSettings
from infra.settings import AdminSettings


class _MarkedItem(Protocol):
    def get_closest_marker(self, name: str) -> Any: ...


@pytest.fixture(scope="session")
def infra_env_path() -> Path:
    """Return the authoritative env file selected by ``make verify-infra``."""
    raw = os.environ.get(ENV_FILE_ENV, "").strip()
    if not raw:
        pytest.fail(f"{ENV_FILE_ENV} must be set; run make verify-infra")
    path = Path(raw).expanduser()
    if not path.is_file():
        pytest.fail(f"authoritative env file not found: {path}; run make infra-env")
    return path


@pytest.fixture(scope="session")
def lakehouse_settings(infra_env_path: Path) -> LakehouseSettings:
    """Load runtime settings from the env file, ignoring ambient exports."""
    return LakehouseSettings.from_env(environ={}, env_file=infra_env_path)


@pytest.fixture(scope="session")
def admin_settings(infra_env_path: Path) -> AdminSettings:
    """Load admin settings from the env file, ignoring ambient exports."""
    return AdminSettings.from_env(environ={}, env_file=infra_env_path)


@pytest.fixture(scope="session")
def streaming_settings(infra_env_path: Path) -> StreamingSettings:
    """Load streaming settings from the env file, ignoring ambient exports."""
    return StreamingSettings.from_env(environ={}, env_file=infra_env_path)


def _preflight_s3_local(items: Iterable[_MarkedItem]) -> None:
    """Fail closed only when a selected test belongs to the storage profile."""
    if not any(item.get_closest_marker("infra_storage") for item in items):
        return

    try:
        infos = socket.getaddrinfo("s3.local", 3900, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        pytest.fail(f"s3.local did not resolve: {exc}; add '127.0.0.1 s3.local' to /etc/hosts")

    addresses = {str(info[4][0]) for info in infos}
    if not addresses:
        pytest.fail("s3.local resolved to no addresses")

    non_loopback = sorted(
        address for address in addresses if not ipaddress.ip_address(address).is_loopback
    )
    if non_loopback:
        pytest.fail(
            "s3.local must resolve only to loopback; add '127.0.0.1 s3.local' to "
            f"/etc/hosts (saw {', '.join(non_loopback)})"
        )


@pytest.fixture(scope="session", autouse=True)
def _s3_local_preflight(request: pytest.FixtureRequest) -> None:
    _preflight_s3_local(request.session.items)
