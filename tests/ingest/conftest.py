"""Shared fixtures for the source ingest runtime tests.

The socket guard is autouse for the whole directory, so the "zero outbound
network attempts" requirement is enforced for every test, including the existing
fixture-shape tests. It also proves itself in ``test_network_guard.py``.
"""

from __future__ import annotations

import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import canadian_buildings.ingest.registry as registry
from canadian_buildings.lakehouse.settings import LakehouseSettings, ScopedKey


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[list[str]]:
    """Block sockets, record attempts, and isolate dlt state under ``tmp_path``."""
    attempts: list[str] = []
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt-data"))
    monkeypatch.setenv("DLT_PROJECT_DIR", str(tmp_path / "dlt-project"))
    monkeypatch.setenv("DLT_LOCAL_DIR", str(tmp_path / "dlt-local"))
    # Production pins these too; deleting them here makes monkeypatch restore
    # the ambient value after each test instead of leaking a tmp_path.
    monkeypatch.delenv("RUNTIME__DLTHUB_TELEMETRY", raising=False)
    monkeypatch.delenv("PIPELINES__ENABLE_RUNTIME_TRACE", raising=False)

    def _blocked(kind: str) -> Any:
        def blocked(*args: Any, **kwargs: Any) -> None:
            attempts.append(kind)
            raise AssertionError("network access attempted during an offline test")

        return blocked

    monkeypatch.setattr(socket.socket, "connect", _blocked("connect"))
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked("connect_ex"))
    monkeypatch.setattr(socket, "create_connection", _blocked("create_connection"))
    monkeypatch.setattr(socket, "getaddrinfo", _blocked("getaddrinfo"))
    yield attempts
    assert attempts == [], f"outbound network attempts: {attempts}"


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give every ingest test a private adapter registry."""
    monkeypatch.setattr(registry, "_ADAPTERS", {})


@pytest.fixture
def settings() -> LakehouseSettings:
    """Return settings with obviously fake scoped keys."""
    return LakehouseSettings(
        landing_rw=ScopedKey(
            access_key_id="GK" + "0" * 24,
            secret_access_key="landing-secret-value",
        ),
        warehouse_rw=ScopedKey(
            access_key_id="GK" + "1" * 24,
            secret_access_key="warehouse-secret-value",
        ),
        serving_rw=ScopedKey(
            access_key_id="GK" + "2" * 24,
            secret_access_key="serving-secret-value",
        ),
    )


@pytest.fixture
def repo_root() -> Path:
    """Return the repository root for state-isolation assertions."""
    return Path(__file__).resolve().parents[2]
