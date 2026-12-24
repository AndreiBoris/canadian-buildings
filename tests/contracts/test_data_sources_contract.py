"""Contract tests for ingestion config files and dim_data_sources projection."""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from pydantic import TypeAdapter, ValidationError

from canadian_buildings.config import (
    CitiesFile,
    DimDataSource,
    FederalSourcesFile,
    HttpDefaultsFile,
    IngestionConfig,
    load_cities,
    load_federal_sources,
    load_http_defaults,
    load_ingestion_config,
    load_yaml,
    project_dim_data_sources,
)
from canadian_buildings.config.schema_export import (
    cities_schema,
    dim_data_sources_schema,
    federal_sources_schema,
    http_defaults_schema,
    property_transactions_schema,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "ingestion/config"
HTTP_DEFAULTS_PATH = CONFIG_DIR / "http_defaults.yaml"
FEDERAL_SOURCES_PATH = CONFIG_DIR / "federal_sources.yaml"
CITIES_PATH = CONFIG_DIR / "cities.yaml"
HTTP_DEFAULTS_SCHEMA = REPO_ROOT / "contracts/http_defaults.schema.json"
FEDERAL_SOURCES_SCHEMA = REPO_ROOT / "contracts/federal_sources.schema.json"
CITIES_SCHEMA = REPO_ROOT / "contracts/cities.schema.json"
DIM_SCHEMA = REPO_ROOT / "contracts/dim_data_sources.schema.json"
PROPERTY_TRANSACTIONS_SCHEMA = REPO_ROOT / "contracts/property_transactions.schema.json"

DIM_ROW_ADAPTER = TypeAdapter(DimDataSource)

HTTP_DEFAULTS_NEGATIVE_CASES = (
    ("http-interval-below-floor", "pagination_interval_ms"),
    ("http-interval-above-ceiling", "pagination_interval_ms"),
    ("invalid-user-agent-env", "user_agent_env"),
    ("retry-max-delay-below-base", "max_delay_ms"),
    ("unknown-http-key", "jitter"),
    ("unknown-http-root-key", "notes"),
)

CITIES_NEGATIVE_CASES = (
    ("city-interval-below-floor", "interval_ms"),
    ("license-url-http", "license_url"),
    ("license-url-space", "license_url"),
    ("invalid-timezone", "source_timezone"),
    ("invalid-csduid", "csduid"),
    ("invalid-geometry-mode", "geometry_mode"),
    ("hyphenated-city-slug", "city_slug"),
    ("hyphenated-source-id", "source_id"),
    ("unknown-city-key", "unexpected"),
    ("unknown-city-root-key", "notes"),
    ("ckan-layer-url", "layer_url"),
    ("arcgis-base-url", "base_url"),
    ("missing-ckan-resource-id", "resource_id"),
    ("duplicate-ckan-resource-id", "duplicate resource_id"),
    ("duplicate-ckan-feed-name", "duplicate feed_name"),
    ("all-ckan-packages-disabled", "at least one enabled package"),
)

FEDERAL_NEGATIVE_CASES = (
    ("gpkg-with-csv-options", "csv_options"),
    ("csv-zip-missing-csv-options", "csv_options"),
    ("missing-jurisdiction-name", "jurisdiction_name"),
    ("hyphenated-source-id", "source_id"),
    ("unknown-federal-key", "unexpected"),
    ("unknown-federal-root-key", "notes"),
)

DUPLICATE_CASES = (
    ("duplicate-source-id", "duplicate source_id"),
    ("duplicate-csduid", "duplicate csduid"),
    ("duplicate-city-slug", "duplicate city_slug"),
)

SCHEMA_CASES = (
    pytest.param(HTTP_DEFAULTS_SCHEMA, http_defaults_schema, id="http-defaults"),
    pytest.param(FEDERAL_SOURCES_SCHEMA, federal_sources_schema, id="federal-sources"),
    pytest.param(CITIES_SCHEMA, cities_schema, id="cities"),
    pytest.param(DIM_SCHEMA, dim_data_sources_schema, id="dim-data-sources"),
    pytest.param(
        PROPERTY_TRANSACTIONS_SCHEMA,
        property_transactions_schema,
        id="property-transactions",
    ),
)

YAML_SCHEMA_CASES = (
    pytest.param(HTTP_DEFAULTS_SCHEMA, HTTP_DEFAULTS_PATH, id="http-defaults"),
    pytest.param(FEDERAL_SOURCES_SCHEMA, FEDERAL_SOURCES_PATH, id="federal-sources"),
    pytest.param(CITIES_SCHEMA, CITIES_PATH, id="cities"),
)


def _tool(name: str) -> str:
    path = shutil.which(name)
    assert path is not None, f"{name} must be on PATH inside the locked toolchain"
    return path


def _check_jsonschema(schema: Path, *instances: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            _tool("check-jsonschema"),
            "--schemafile",
            str(schema),
            *(str(instance) for instance in instances),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _raw_yaml(path: Path) -> dict[str, Any]:
    data = load_yaml(path)
    assert isinstance(data, dict)
    return cast(dict[str, Any], data)


def _raw_combined() -> dict[str, Any]:
    http_defaults = _raw_yaml(HTTP_DEFAULTS_PATH)
    federal_sources = _raw_yaml(FEDERAL_SOURCES_PATH)
    cities = _raw_yaml(CITIES_PATH)
    return {
        "http_defaults": http_defaults["http_defaults"],
        "federal_sources": federal_sources["federal_sources"],
        "cities": cities["cities"],
    }


def _find_city(config: dict[str, Any], adapter_type: str) -> dict[str, Any]:
    return cast(
        dict[str, Any],
        next(city for city in config["cities"] if city["adapter_type"] == adapter_type),
    )


def _find_federal(config: dict[str, Any], archive_format: str) -> dict[str, Any]:
    return cast(
        dict[str, Any],
        next(
            source
            for source in config["federal_sources"]
            if source["archive_format"] == archive_format
        ),
    )


def _write_json(path: Path, value: Any) -> Path:
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    return path


def _write_yaml(path: Path, value: Any) -> Path:
    path.write_text(
        yaml.safe_dump(value, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return path


def _mutate_http_defaults(config: dict[str, Any], case: str) -> None:
    defaults = config["http_defaults"]
    if case == "http-interval-below-floor":
        defaults["pagination_interval_ms"] = 250
    elif case == "http-interval-above-ceiling":
        defaults["pagination_interval_ms"] = 1500
    elif case == "invalid-user-agent-env":
        defaults["user_agent_env"] = "not an env var"
    elif case == "retry-max-delay-below-base":
        defaults["retry"]["max_delay_ms"] = defaults["retry"]["base_delay_ms"] - 1
    elif case == "unknown-http-key":
        defaults["retry"]["jitter"] = True
    elif case == "unknown-http-root-key":
        config["notes"] = "not allowed"
    else:
        raise AssertionError(f"unknown mutation case: {case}")


def _mutate_cities(config: dict[str, Any], case: str) -> None:
    ckan_city = _find_city(config, "ckan_static_csv")
    arcgis_city = _find_city(config, "arcgis_rest_geojson")

    if case == "city-interval-below-floor":
        ckan_city["pagination"]["interval_ms"] = 250
    elif case == "license-url-http":
        ckan_city["license"]["license_url"] = "http://example.com/licence"
    elif case == "license-url-space":
        ckan_city["license"]["license_url"] = "https://exa mple.com"
    elif case == "invalid-timezone":
        ckan_city["source_timezone"] = "Not/AZone"
    elif case == "invalid-csduid":
        ckan_city["csduid"] = "35200"
    elif case == "invalid-geometry-mode":
        ckan_city["geometry_mode"] = "native_points"
    elif case == "hyphenated-city-slug":
        ckan_city["city_slug"] = "st-catharines"
    elif case == "hyphenated-source-id":
        ckan_city["source_id"] = "toronto-building-permits"
    elif case == "unknown-city-key":
        ckan_city["unexpected"] = True
    elif case == "unknown-city-root-key":
        config["notes"] = "not allowed"
    elif case == "ckan-layer-url":
        ckan_city["endpoint"]["layer_url"] = "https://example.com/layer"
    elif case == "arcgis-base-url":
        arcgis_city["endpoint"]["base_url"] = "https://example.com/api"
    elif case == "missing-ckan-resource-id":
        del ckan_city["endpoint"]["packages"][0]["resource_id"]
    elif case == "duplicate-ckan-resource-id":
        packages = ckan_city["endpoint"]["packages"]
        packages[1]["resource_id"] = packages[0]["resource_id"]
    elif case == "duplicate-ckan-feed-name":
        packages = ckan_city["endpoint"]["packages"]
        packages[1]["feed_name"] = packages[0]["feed_name"]
    elif case == "all-ckan-packages-disabled":
        for package in ckan_city["endpoint"]["packages"]:
            package["enabled"] = False
    else:
        raise AssertionError(f"unknown mutation case: {case}")


def _mutate_federal(config: dict[str, Any], case: str) -> None:
    gpkg_source = _find_federal(config, "gpkg_zip")
    csv_source = _find_federal(config, "csv_zip")

    if case == "gpkg-with-csv-options":
        gpkg_source["csv_options"] = {
            "encoding": "utf-8",
            "quote": '"',
            "escape": '"',
            "all_varchar": True,
        }
    elif case == "csv-zip-missing-csv-options":
        del csv_source["csv_options"]
    elif case == "missing-jurisdiction-name":
        del gpkg_source["jurisdiction_name"]
    elif case == "hyphenated-source-id":
        gpkg_source["source_id"] = "statcan-odb-v3-on"
    elif case == "unknown-federal-key":
        gpkg_source["unexpected"] = True
    elif case == "unknown-federal-root-key":
        config["notes"] = "not allowed"
    else:
        raise AssertionError(f"unknown mutation case: {case}")


def _mutate_combined(config: dict[str, Any], case: str) -> None:
    if case == "duplicate-source-id":
        config["federal_sources"][0]["source_id"] = config["cities"][0]["source_id"]
    elif case == "duplicate-csduid":
        config["cities"][1]["csduid"] = config["cities"][0]["csduid"]
    elif case == "duplicate-city-slug":
        config["cities"][1]["city_slug"] = config["cities"][0]["city_slug"]
    else:
        raise AssertionError(f"unknown mutation case: {case}")


def test_config_files_load_from_yaml() -> None:
    defaults = load_http_defaults()
    federal_sources = load_federal_sources()
    cities = load_cities()
    config = load_ingestion_config()

    assert defaults.user_agent_env == "APP_USER_AGENT"
    assert federal_sources
    assert cities
    assert config.http_defaults == defaults
    assert config.federal_sources == federal_sources
    assert config.cities == cities


@pytest.mark.parametrize(("schema_path", "yaml_path"), YAML_SCHEMA_CASES)
def test_config_yaml_matches_check_jsonschema(schema_path: Path, yaml_path: Path) -> None:
    result = _check_jsonschema(schema_path, yaml_path)
    assert result.returncode == 0, result.stdout + result.stderr


def test_check_jsonschema_rejects_invalid_city_yaml(tmp_path: Path) -> None:
    config = copy.deepcopy(_raw_yaml(CITIES_PATH))
    _mutate_cities(config, "invalid-geometry-mode")
    bad_file = _write_yaml(tmp_path / "cities.yaml", config)

    result = _check_jsonschema(CITIES_SCHEMA, bad_file)
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert "geometry_mode" in output


@pytest.mark.parametrize(("case", "fragment"), HTTP_DEFAULTS_NEGATIVE_CASES)
def test_http_defaults_file_rejects_invalid_input(case: str, fragment: str) -> None:
    config = copy.deepcopy(_raw_yaml(HTTP_DEFAULTS_PATH))
    _mutate_http_defaults(config, case)
    with pytest.raises(ValidationError, match=fragment):
        HttpDefaultsFile.model_validate(config)


@pytest.mark.parametrize(("case", "fragment"), CITIES_NEGATIVE_CASES)
def test_cities_file_rejects_invalid_input(case: str, fragment: str) -> None:
    config = copy.deepcopy(_raw_yaml(CITIES_PATH))
    _mutate_cities(config, case)
    with pytest.raises(ValidationError, match=fragment):
        CitiesFile.model_validate(config)


@pytest.mark.parametrize(("case", "fragment"), FEDERAL_NEGATIVE_CASES)
def test_federal_sources_file_rejects_invalid_input(case: str, fragment: str) -> None:
    config = copy.deepcopy(_raw_yaml(FEDERAL_SOURCES_PATH))
    _mutate_federal(config, case)
    with pytest.raises(ValidationError, match=fragment):
        FederalSourcesFile.model_validate(config)


@pytest.mark.parametrize(("case", "fragment"), DUPLICATE_CASES)
def test_ingestion_config_rejects_duplicate_keys(case: str, fragment: str) -> None:
    config = copy.deepcopy(_raw_combined())
    _mutate_combined(config, case)
    with pytest.raises(ValidationError, match=fragment):
        IngestionConfig.model_validate(config)


@pytest.mark.parametrize(("schema_path", "schema_factory"), SCHEMA_CASES)
def test_committed_schemas_match_models(
    schema_path: Path, schema_factory: Callable[[], dict[str, Any]]
) -> None:
    committed = json.loads(schema_path.read_text(encoding="utf-8"))
    generated = schema_factory()
    assert committed == generated, f"{schema_path.name} is stale; run `make contracts`."


def test_source_ids_are_unique() -> None:
    config = load_ingestion_config()
    source_ids = [source.source_id for source in (*config.federal_sources, *config.cities)]
    assert len(source_ids) == len(set(source_ids))


def test_municipal_csduids_and_slugs_are_unique() -> None:
    cities = load_ingestion_config().cities
    assert len({city.csduid for city in cities}) == len(cities)
    assert len({city.city_slug for city in cities}) == len(cities)


def test_every_source_projects_to_a_valid_dim_data_sources_row(
    tmp_path: Path,
) -> None:
    config = load_ingestion_config()
    rows = project_dim_data_sources(config)

    assert len(rows) == len(config.federal_sources) + len(config.cities)
    assert {row.jurisdiction_level for row in rows} == {"federal", "municipal"}
    assert all(row.csduid is None for row in rows if row.jurisdiction_level == "federal")
    assert all(row.csduid is not None for row in rows if row.jurisdiction_level == "municipal")

    federal_by_id = {source.source_id: source for source in config.federal_sources}
    municipal_by_id = {city.source_id: city for city in config.cities}
    for row in rows:
        if row.jurisdiction_level == "federal":
            source = federal_by_id[row.source_id]
            assert row.jurisdiction_name == source.jurisdiction_name
            assert row.is_active is True
        else:
            city = municipal_by_id[row.source_id]
            assert row.jurisdiction_name == city.city_name
            assert row.is_active == city.enabled

    instances = [
        _write_json(tmp_path / f"{row.source_id}.json", row.model_dump(mode="json")) for row in rows
    ]
    result = _check_jsonschema(DIM_SCHEMA, *instances)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("jurisdiction_level", "csduid"),
    [("municipal", None), ("federal", "3520005")],
)
def test_dim_schema_rejects_csduid_for_wrong_jurisdiction(
    tmp_path: Path, jurisdiction_level: str, csduid: str | None
) -> None:
    rows = project_dim_data_sources(load_ingestion_config())
    row = next(item for item in rows if item.jurisdiction_level == jurisdiction_level)
    data = row.model_dump(mode="json")
    data["csduid"] = csduid

    with pytest.raises(ValidationError, match="csduid"):
        DIM_ROW_ADAPTER.validate_python(data)

    instance = _write_json(tmp_path / "bad-dim-row.json", data)
    result = _check_jsonschema(DIM_SCHEMA, instance)
    assert result.returncode != 0
    assert "csduid" in result.stdout + result.stderr


def test_dim_schema_rejects_unknown_adapter_type(tmp_path: Path) -> None:
    rows = project_dim_data_sources(load_ingestion_config())
    data = rows[0].model_dump(mode="json")
    data["adapter_type"] = "not_an_adapter"

    with pytest.raises(ValidationError, match="adapter_type"):
        DIM_ROW_ADAPTER.validate_python(data)

    instance = _write_json(tmp_path / "bad-adapter-row.json", data)
    result = _check_jsonschema(DIM_SCHEMA, instance)
    output = result.stdout + result.stderr
    assert result.returncode != 0
    assert "adapter_type" in output
