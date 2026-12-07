"""Canonical offline fixture discovery and ``USE_FIXTURES`` parsing."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from .loader import load_ingestion_config
from .models import (
    AdapterType,
    ArcgisCity,
    CkanCity,
    CsvZipFederalSource,
    GpkgZipFederalSource,
    IngestionConfig,
)

USE_FIXTURES_ENV: Final = "USE_FIXTURES"
FIXTURES_DIR: Final = Path(__file__).resolve().parents[3] / "tests" / "fixtures"
PROPERTY_TRANSACTIONS_SOURCE_ID: Final = "property_transactions"
PROPERTY_TRANSACTIONS_FIXTURE: Final = FIXTURES_DIR / "transactions" / "property_transactions.jsonl"

FixtureFormat = Literal["csv", "geojson", "jsonl"]

_TRUTHY: Final = frozenset({"1", "true", "t", "yes", "y", "on"})
_FALSY: Final = frozenset({"0", "false", "f", "no", "n", "off"})
_SUFFIXES: Final[dict[FixtureFormat, str]] = {
    "csv": ".csv",
    "geojson": ".geojson",
    "jsonl": ".jsonl",
}


@dataclass(frozen=True)
class FixtureSpec:
    source_id: str
    path: Path
    file_format: FixtureFormat
    city_slug: str | None = None
    csduid: str | None = None
    adapter_type: AdapterType | None = None
    archive_format: Literal["gpkg_zip", "csv_zip"] | None = None


def parse_use_fixtures(value: str | None) -> bool:
    if value is None:
        return False
    normalized = value.strip().lower()
    if normalized in _TRUTHY:
        return True
    if normalized in _FALSY:
        return False
    raise ValueError(
        f"{USE_FIXTURES_ENV} must be one of {', '.join(sorted(_TRUTHY | _FALSY))}; got {value!r}"
    )


def use_fixtures(environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return parse_use_fixtures(env.get(USE_FIXTURES_ENV))


def fixtures_dir(override: str | Path | None = None) -> Path:
    return Path(override).resolve() if override is not None else FIXTURES_DIR


def _federal_format(source: GpkgZipFederalSource | CsvZipFederalSource) -> FixtureFormat:
    if isinstance(source, GpkgZipFederalSource):
        return "geojson"
    return "csv"


def _city_format(city: CkanCity | ArcgisCity) -> FixtureFormat:
    if isinstance(city, CkanCity):
        return "csv"
    return "geojson"


def _path(root: Path, category: str, source_id: str, file_format: FixtureFormat) -> Path:
    return root / category / f"{source_id}{_SUFFIXES[file_format]}"


def fixture_specs(
    config: IngestionConfig | None = None,
    fixtures_root: str | Path | None = None,
) -> list[FixtureSpec]:
    resolved = load_ingestion_config() if config is None else config
    root = fixtures_dir(fixtures_root)
    specs: list[FixtureSpec] = []

    for source in resolved.federal_sources:
        file_format = _federal_format(source)
        specs.append(
            FixtureSpec(
                source_id=source.source_id,
                path=_path(root, "statcan", source.source_id, file_format),
                file_format=file_format,
                adapter_type=source.adapter_type,
                archive_format=source.archive_format,
            )
        )

    for city in resolved.cities:
        if not city.enabled:
            continue
        file_format = _city_format(city)
        specs.append(
            FixtureSpec(
                source_id=city.source_id,
                path=_path(root, "municipal", city.source_id, file_format),
                file_format=file_format,
                city_slug=city.city_slug,
                csduid=city.csduid,
                adapter_type=city.adapter_type,
            )
        )

    specs.append(
        FixtureSpec(
            source_id=PROPERTY_TRANSACTIONS_SOURCE_ID,
            path=root / "transactions" / "property_transactions.jsonl",
            file_format="jsonl",
        )
    )
    return specs


def fixture_paths(
    config: IngestionConfig | None = None,
    fixtures_root: str | Path | None = None,
) -> dict[str, Path]:
    return {spec.source_id: spec.path for spec in fixture_specs(config, fixtures_root)}


def fixture_path(
    source_id: str,
    *,
    config: IngestionConfig | None = None,
    fixtures_root: str | Path | None = None,
) -> Path:
    try:
        return fixture_paths(config, fixtures_root)[source_id]
    except KeyError as exc:
        raise KeyError(f"no fixture configured for source_id {source_id!r}") from exc
