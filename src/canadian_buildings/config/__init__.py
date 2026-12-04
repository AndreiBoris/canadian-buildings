"""Declarative ingestion config models, loaders, and projections."""

from .loader import (
    DEFAULT_CITIES_PATH,
    DEFAULT_FEDERAL_SOURCES_PATH,
    DEFAULT_HTTP_DEFAULTS_PATH,
    load_cities,
    load_federal_sources,
    load_http_defaults,
    load_ingestion_config,
    load_yaml,
    load_yaml_model,
)
from .models import (
    CitiesFile,
    DimDataSource,
    FederalDimDataSource,
    FederalSourcesFile,
    HttpDefaultsFile,
    IngestionConfig,
    MunicipalDimDataSource,
)
from .projection import project_dim_data_sources

__all__ = [
    "DEFAULT_CITIES_PATH",
    "DEFAULT_FEDERAL_SOURCES_PATH",
    "DEFAULT_HTTP_DEFAULTS_PATH",
    "CitiesFile",
    "DimDataSource",
    "FederalDimDataSource",
    "FederalSourcesFile",
    "HttpDefaultsFile",
    "IngestionConfig",
    "MunicipalDimDataSource",
    "load_cities",
    "load_federal_sources",
    "load_http_defaults",
    "load_ingestion_config",
    "load_yaml",
    "load_yaml_model",
    "project_dim_data_sources",
]
