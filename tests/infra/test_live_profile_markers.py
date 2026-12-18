"""Offline checks for profile-scoped live markers and the S3 preflight."""

from __future__ import annotations

import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from tests.infra.live.conftest import _preflight_s3_local

REPO_ROOT = Path(__file__).resolve().parents[2]
LIVE_DIR = "tests/infra/live"
STORAGE_MODULES = (
    "test_s3_scoped_keys.py",
    "test_s3_lifecycle.py",
    "test_postgres_isolation.py",
    "test_iceberg_roundtrip.py",
    "test_dlt_write_path.py",
)
STREAMING_MODULE = "test_redpanda_streaming.py"


class FakeItem:
    def __init__(self, storage_marker: object | None) -> None:
        self._storage_marker = storage_marker

    def get_closest_marker(self, name: str) -> object | None:
        if name == "infra_storage":
            return self._storage_marker
        return None


def _collect(expression: str) -> str:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-m",
            expression,
            LIVE_DIR,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_storage_marker_selects_the_five_storage_modules() -> None:
    output = _collect("infra and infra_storage")

    for module in STORAGE_MODULES:
        assert module in output
    assert STREAMING_MODULE not in output


def test_streaming_marker_selects_only_the_redpanda_module() -> None:
    output = _collect("infra and infra_streaming")

    assert STREAMING_MODULE in output
    for module in STORAGE_MODULES:
        assert module not in output


def test_preflight_skips_streaming_only_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise socket.gaierror("no DNS")

    monkeypatch.setattr("tests.infra.live.conftest.socket.getaddrinfo", fail)

    _preflight_s3_local([FakeItem(None)])


def test_preflight_fails_closed_for_storage_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise socket.gaierror("no DNS")

    monkeypatch.setattr("tests.infra.live.conftest.socket.getaddrinfo", fail)

    with pytest.raises(pytest.fail.Exception):
        _preflight_s3_local([FakeItem(object())])
