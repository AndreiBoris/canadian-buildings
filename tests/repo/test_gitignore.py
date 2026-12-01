"""Regression tests for repository ignore rules."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

IGNORED_PATHS = (
    ".env",
    ".env.local",
    "subdir/.env",
    # Ticket acceptance path: matches /data/ and *.parquet.
    "data/raw.parquet",
    # Independent /data/ and *.parquet coverage.
    "data/raw.json",
    "exports/raw.parquet",
    "sample.duckdb",
    "sample.duckdb.wal",
    "odb.gpkg",
    "map.pmtiles",
    "permits.csv",
    "addresses.geojson",
    "roads.shp",
    "roads.dbf",
    "roads.shx",
    "roads.prj",
    "roads.cpg",
    "archive.zip",
    "volumes/postgres/data",
    "landing/source.json",
    # Independent storage-root coverage.
    "warehouse/metadata.json",
    "serving/index.json",
    "app.log",
    # Independent logs/ coverage.
    "logs/run.txt",
    "tests/fixtures/.env",
    "tests/fixtures/.env.example",
    "tests/fixtures/debug.log",
    "tests/fixtures/__pycache__/foo.pyc",
    ".coverage",
    ".coverage.report",
    "coverage.xml",
    "htmlcov/index.html",
)

NOT_IGNORED_PATHS = (
    ".env.example",
    "tests/fixtures/sample.csv",
    "tests/fixtures/municipal/sample.csv",
    "ingestion/data/loader.py",
)


def _git_check_ignore(path: str) -> bool:
    result = subprocess.run(
        [
            "git",
            "-c",
            "core.excludesFile=/dev/null",
            "check-ignore",
            "-q",
            "--no-index",
            "--",
            path,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode not in (0, 1):
        raise AssertionError(
            f"git check-ignore failed for {path!r} ({result.returncode}): {result.stderr.strip()}"
        )
    return result.returncode == 0


@pytest.mark.parametrize("path", IGNORED_PATHS)
def test_sensitive_and_raw_data_paths_are_ignored(path: str) -> None:
    assert _git_check_ignore(path), f"{path} must be ignored"


@pytest.mark.parametrize("path", NOT_IGNORED_PATHS)
def test_exception_paths_are_not_ignored(path: str) -> None:
    assert not _git_check_ignore(path), f"{path} must not be ignored"
