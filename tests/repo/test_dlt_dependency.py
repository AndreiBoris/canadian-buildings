"""Offline guards for the dlt dependency and its Apache 2.0 licensing boundary.

The Phase 2 spike may only use the Apache 2.0 OSS ``dlt`` distribution. The
commercial dltHub Iceberg destination toolkit must never enter the lock, and the
lock must stay resolved for the pinned Python 3.14 interpreter. Deleting these
assertions re-opens the boundary: nothing else in ``make verify`` inspects the
resolved dependency graph.
"""

from __future__ import annotations

import importlib.metadata
import re
import tomllib
from pathlib import Path
from typing import Any, Final

REPO_ROOT: Final = Path(__file__).resolve().parents[2]
PYPROJECT_PATH: Final = REPO_ROOT / "pyproject.toml"
LOCK_PATH: Final = REPO_ROOT / "uv.lock"
DENIED_PACKAGES: Final = frozenset({"dlt-plus", "dlthub", "dlt-iceberg"})
DLT_REQUIREMENT_RE: Final = re.compile(r"^dlt(?:\[[^\]]+\])?(?:[\s<>=!~;]|$)")
PYTHON_PIN: Final = "==3.14.*"


def _pyproject() -> dict[str, Any]:
    return tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))


def _dependencies() -> list[str]:
    project = _pyproject()["project"]
    assert isinstance(project, dict), "pyproject.toml must declare a [project] table"
    dependencies = project["dependencies"]
    assert isinstance(dependencies, list), "pyproject.toml must declare dependencies"
    return [str(dependency) for dependency in dependencies]


def _lock() -> dict[str, Any]:
    return tomllib.loads(LOCK_PATH.read_text(encoding="utf-8"))


def _locked_packages() -> dict[str, str]:
    packages = _lock()["package"]
    assert isinstance(packages, list), "uv.lock must contain a package list"
    return {str(package["name"]): str(package["version"]) for package in packages}


def test_dlt_is_a_direct_dependency_with_optional_extras() -> None:
    matches = [dependency for dependency in _dependencies() if DLT_REQUIREMENT_RE.match(dependency)]

    assert matches, "pyproject.toml must declare a direct dlt dependency"
    assert not [dependency for dependency in _dependencies() if dependency.startswith("dlt-plus")]


def test_lock_contains_the_apache_dlt_distribution_only() -> None:
    locked = _locked_packages()

    assert "dlt" in locked, "uv.lock must pin the Apache 2.0 dlt distribution"
    assert DENIED_PACKAGES.isdisjoint(locked), (
        f"commercial dlt packages must never be locked: {sorted(DENIED_PACKAGES & set(locked))}"
    )


def test_locked_dlt_matches_the_baked_environment() -> None:
    locked = _locked_packages()

    assert importlib.metadata.version("dlt") == locked["dlt"], (
        "the baked /opt/venv dlt version drifted from uv.lock; rebuild the sandbox"
    )


def test_project_python_stays_pinned_to_3_14() -> None:
    project = _pyproject()["project"]
    assert isinstance(project, dict)
    assert project["requires-python"] == PYTHON_PIN
    assert _lock()["requires-python"] == PYTHON_PIN
