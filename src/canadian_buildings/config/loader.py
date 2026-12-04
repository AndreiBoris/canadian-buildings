"""Reusable YAML loaders for declarative config models."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from .models import (
    CitiesFile,
    City,
    FederalSource,
    FederalSourcesFile,
    HttpDefaults,
    HttpDefaultsFile,
    IngestionConfig,
)

CONFIG_DIR = Path(__file__).resolve().parents[3] / "ingestion" / "config"
DEFAULT_HTTP_DEFAULTS_PATH = CONFIG_DIR / "http_defaults.yaml"
DEFAULT_FEDERAL_SOURCES_PATH = CONFIG_DIR / "federal_sources.yaml"
DEFAULT_CITIES_PATH = CONFIG_DIR / "cities.yaml"


def load_yaml(path: str | Path) -> Any:
    with Path(path).open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def load_yaml_model[ModelT: BaseModel](path: str | Path, model_type: type[ModelT]) -> ModelT:
    return model_type.model_validate(load_yaml(path))


def load_http_defaults(
    path: str | Path = DEFAULT_HTTP_DEFAULTS_PATH,
) -> HttpDefaults:
    return load_yaml_model(path, HttpDefaultsFile).http_defaults


def load_federal_sources(
    path: str | Path = DEFAULT_FEDERAL_SOURCES_PATH,
) -> list[FederalSource]:
    return load_yaml_model(path, FederalSourcesFile).federal_sources


def load_cities(path: str | Path = DEFAULT_CITIES_PATH) -> list[City]:
    return load_yaml_model(path, CitiesFile).cities


def load_ingestion_config(
    http_defaults_path: str | Path = DEFAULT_HTTP_DEFAULTS_PATH,
    federal_sources_path: str | Path = DEFAULT_FEDERAL_SOURCES_PATH,
    cities_path: str | Path = DEFAULT_CITIES_PATH,
) -> IngestionConfig:
    return IngestionConfig(
        http_defaults=load_http_defaults(http_defaults_path),
        federal_sources=load_federal_sources(federal_sources_path),
        cities=load_cities(cities_path),
    )
