"""Offline guards for the GIS geometry dependency and its wheel matrix.

The ODB GeoPackage is read with stdlib ``sqlite3`` and converted to WKT with
``shapely``; the GDAL stack (``pyogrio``/``fiona``/``pyproj``) is deliberately
not locked, so the adapter has no GDAL wheel to resolve. Deleting these
assertions re-opens the dependency boundary: nothing else in ``make verify``
inspects the resolved wheel graph for the geometry backend.
"""

from __future__ import annotations

import importlib.metadata
import re
import tomllib
from pathlib import Path
from typing import Any, Final

import pytest

REPO_ROOT: Final = Path(__file__).resolve().parents[2]
PYPROJECT_PATH: Final = REPO_ROOT / "pyproject.toml"
LOCK_PATH: Final = REPO_ROOT / "uv.lock"
GIS_REQUIREMENT_RE: Final = re.compile(r"^shapely(?:\[[^\]]+\])?(?:[\s<>=!~;]|$)")
PYTHON_TAG_RE: Final = re.compile(r"cp314|abi3")

# shapely is the direct dependency; numpy is its transitive array backend and
# must ship wheels for the same targets because the lock forbids source builds.
GIS_PACKAGES: Final = ("shapely", "numpy")
WHEEL_TARGETS: Final = (
    ("macosx", "arm64"),
    ("manylinux", "aarch64"),
    ("manylinux", "x86_64"),
)
DENIED_PACKAGES: Final = frozenset({"pyogrio", "fiona", "gdal", "pyproj", "geopandas"})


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


def test_shapely_is_a_direct_dependency() -> None:
    dependencies = _pyproject()["project"]["dependencies"]
    assert isinstance(dependencies, list)
    assert any(GIS_REQUIREMENT_RE.match(str(dependency)) for dependency in dependencies)


def test_lock_stays_free_of_gdal_dependencies() -> None:
    locked = _locked_packages()

    assert DENIED_PACKAGES.isdisjoint(locked), (
        f"the GDAL stack must stay out of the lock: {sorted(DENIED_PACKAGES & set(locked))}"
    )


@pytest.mark.parametrize("package_name", GIS_PACKAGES)
def test_lock_contains_cp314_wheels_for_every_target_platform(package_name: str) -> None:
    package = _locked_packages().get(package_name)
    assert package is not None, f"uv.lock must pin {package_name}"

    wheels = [url for url in _wheel_urls(package) if PYTHON_TAG_RE.search(url)]
    assert wheels, f"uv.lock must contain a cp314 or abi3 {package_name} wheel"

    for platform_tag, arch in WHEEL_TARGETS:
        assert any(platform_tag in url and arch in url for url in wheels), (
            package_name,
            platform_tag,
            arch,
            wheels,
        )


@pytest.mark.parametrize("package_name", GIS_PACKAGES)
def test_locked_gis_packages_match_the_baked_environment(package_name: str) -> None:
    locked = _locked_packages().get(package_name)
    assert locked is not None, f"uv.lock must pin {package_name}"

    try:
        baked = importlib.metadata.version(package_name)
    except importlib.metadata.PackageNotFoundError:
        pytest.fail(
            f"{package_name} is missing from the baked environment; "
            "run make lock on the host and rebuild the sandbox"
        )

    assert baked == locked["version"], (
        f"the baked /opt/venv {package_name} version drifted from uv.lock; rebuild the sandbox"
    )
