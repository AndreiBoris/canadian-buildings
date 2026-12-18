"""Offline guards for the Apache 2.0 Kafka client and its wheel matrix."""

from __future__ import annotations

import importlib.metadata
import re
import tomllib
from pathlib import Path
from typing import Any, Final

REPO_ROOT: Final = Path(__file__).resolve().parents[2]
PYPROJECT_PATH: Final = REPO_ROOT / "pyproject.toml"
LOCK_PATH: Final = REPO_ROOT / "uv.lock"
CLIENT_REQUIREMENT_RE: Final = re.compile(r"^confluent-kafka(?:\[[^\]]+\])?(?:[\s<>=!~;]|$)")
PYTHON_TAG_RE: Final = re.compile(r"cp314|abi3")


def _pyproject() -> dict[str, Any]:
    return tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))


def _lock() -> dict[str, Any]:
    return tomllib.loads(LOCK_PATH.read_text(encoding="utf-8"))


def _locked_packages() -> dict[str, dict[str, Any]]:
    packages = _lock()["package"]
    assert isinstance(packages, list)
    return {str(package["name"]): package for package in packages}


def _wheel_urls(package: dict[str, Any]) -> list[str]:
    wheels = package.get("wheels") or []
    assert isinstance(wheels, list)
    return [str(wheel["url"]) for wheel in wheels if isinstance(wheel, dict) and "url" in wheel]


def test_confluent_kafka_is_a_direct_dependency() -> None:
    dependencies = _pyproject()["project"]["dependencies"]
    assert isinstance(dependencies, list)
    assert any(CLIENT_REQUIREMENT_RE.match(str(dependency)) for dependency in dependencies)


def test_lock_contains_cp314_wheels_for_every_target_platform() -> None:
    package = _locked_packages().get("confluent-kafka")
    assert package is not None, "uv.lock must pin confluent-kafka"

    wheels = [url for url in _wheel_urls(package) if PYTHON_TAG_RE.search(url)]
    assert wheels, "uv.lock must contain a cp314 or abi3 confluent-kafka wheel"

    assert any("macosx" in url and "arm64" in url for url in wheels), wheels
    assert any("manylinux" in url and "aarch64" in url for url in wheels), wheels
    assert any("manylinux" in url and "x86_64" in url for url in wheels), wheels


def test_locked_client_matches_the_baked_environment() -> None:
    locked = _locked_packages()["confluent-kafka"]

    assert importlib.metadata.version("confluent-kafka") == locked["version"], (
        "the baked /opt/venv confluent-kafka version drifted from uv.lock; rebuild the sandbox"
    )
