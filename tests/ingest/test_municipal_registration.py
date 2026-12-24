"""Built-in municipal registration and CLI discovery/offline execution."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from tests.ingest.fakes import FakeCatalog, rows_adapter

from canadian_buildings.config import DEFAULT_CITIES_PATH, load_ingestion_config
from canadian_buildings.config.models import ArcgisCity
from canadian_buildings.ingest.builtin import build_builtin_adapters
from canadian_buildings.ingest.cli import main
from canadian_buildings.ingest.errors import IngestConfigError
from canadian_buildings.ingest.iceberg_destination import (
    INGEST_NAMESPACE,
    build_raw_iceberg_destination,
)
from canadian_buildings.ingest.registry import (
    register_adapter,
    registered_adapters,
    sync_registry,
)
from canadian_buildings.ingest.statcan import StatcanOdaAdapter
from canadian_buildings.ingest.statcan.common import configured_csduids
from canadian_buildings.lakehouse.settings import LakehouseSettings

FIXED_TIME = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
BATCH = "batch-fixed"
EXPECTED_TABLES = {
    "toronto_building_permits": "toronto_permits_raw",
    "brampton_building_permits": "brampton_permits_raw",
    "kitchener_building_permits": "kitchener_permits_raw",
}
# The federal StatCan adapters are in the built-in set, so CLI discovery
# and no-source runs cover both producers.
STATCAN_TABLES = {
    "statcan_oda_v1_on": "statcan_oda_raw",
    "statcan_odb_v3_on": "statcan_odb_raw",
}
BUILTIN_TABLES = {**EXPECTED_TABLES, **STATCAN_TABLES}


def _destination_factory(catalog: FakeCatalog):
    return lambda settings, namespace: build_raw_iceberg_destination(
        settings,
        namespace,
        catalog_factory=cast(Any, lambda _: catalog),
    )


def _run_cli(
    argv: list[str],
    settings: LakehouseSettings,
    catalog: FakeCatalog,
    tmp_path: Path,
    *,
    environ: dict[str, str] | None = None,
    **kwargs: Any,
) -> int:
    return main(
        argv,
        environ=environ if environ is not None else {"XDG_CACHE_HOME": str(tmp_path)},
        adapters=None,
        config=None,
        settings=settings,
        destination_factory=_destination_factory(catalog),
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: BATCH,
        sleep=lambda _: None,
        **kwargs,
    )


def _sync(config: Any | None = None) -> None:
    sync_registry(build_builtin_adapters(config or load_ingestion_config()))


def test_load_ingestion_config_does_not_register_builtins() -> None:
    load_ingestion_config()

    assert registered_adapters() == {}


def test_build_builtin_adapters_includes_enabled_sources() -> None:
    config = load_ingestion_config()

    desired = build_builtin_adapters(config)

    assert set(desired) == set(BUILTIN_TABLES)
    assert {source_id: adapter.spec().table_name for source_id, adapter in desired.items()} == (
        BUILTIN_TABLES
    )


def test_build_builtin_adapters_omits_disabled_city() -> None:
    config = copy.deepcopy(load_ingestion_config())
    next(
        city for city in config.cities if city.source_id == "brampton_building_permits"
    ).enabled = False

    desired = build_builtin_adapters(config)

    assert set(desired) == set(BUILTIN_TABLES) - {"brampton_building_permits"}


def test_builtin_adapters_expose_registration_keys() -> None:
    desired = build_builtin_adapters(load_ingestion_config())

    for adapter in desired.values():
        assert callable(getattr(adapter, "registration_identity", None))
        assert callable(getattr(adapter, "registration_key", None))


def test_sync_registry_is_idempotent() -> None:
    config = load_ingestion_config()

    _sync(config)
    before = registered_adapters()
    _sync(config)
    after = registered_adapters()

    assert set(after) == set(BUILTIN_TABLES)
    assert after == before
    assert all(after[source_id] is before[source_id] for source_id in before)


def test_conflicting_adapter_fails_closed() -> None:
    config = load_ingestion_config()
    register_adapter(rows_adapter("toronto_building_permits", [{"a": "1"}]))
    before = registered_adapters()

    with pytest.raises(IngestConfigError, match="different configuration"):
        _sync(config)

    assert registered_adapters() == before


def test_conflict_on_later_city_does_not_partially_register() -> None:
    config = load_ingestion_config()
    register_adapter(rows_adapter("kitchener_building_permits", [{"a": "1"}]))
    before = registered_adapters()

    with pytest.raises(IngestConfigError, match="different configuration"):
        _sync(config)

    assert registered_adapters() == before
    assert set(registered_adapters()) == {"kitchener_building_permits"}


def test_changed_city_config_fails_closed() -> None:
    config = load_ingestion_config()
    _sync(config)
    before = registered_adapters()
    changed = copy.deepcopy(config)
    brampton = next(
        city for city in changed.cities if city.source_id == "brampton_building_permits"
    )
    assert isinstance(brampton, ArcgisCity)
    brampton.pagination.max_record_count += 1

    with pytest.raises(IngestConfigError, match="different configuration"):
        _sync(changed)

    assert registered_adapters() == before


def test_disabled_city_is_unregistered() -> None:
    config = load_ingestion_config()
    _sync(config)
    disabled = copy.deepcopy(config)
    next(
        city for city in disabled.cities if city.source_id == "brampton_building_permits"
    ).enabled = False

    _sync(disabled)

    registry = registered_adapters()
    assert "brampton_building_permits" not in registry
    assert set(registry) == set(BUILTIN_TABLES) - {"brampton_building_permits"}
    oda = registry["statcan_oda_v1_on"]
    assert isinstance(oda, StatcanOdaAdapter)
    assert oda.csduids == configured_csduids(disabled)


def test_re_enabling_city_reregisters() -> None:
    config = load_ingestion_config()
    _sync(config)
    disabled = copy.deepcopy(config)
    next(
        city for city in disabled.cities if city.source_id == "brampton_building_permits"
    ).enabled = False
    _sync(disabled)
    assert "brampton_building_permits" not in registered_adapters()

    _sync(config)

    registry = registered_adapters()
    assert "brampton_building_permits" in registry
    oda = registry["statcan_oda_v1_on"]
    assert isinstance(oda, StatcanOdaAdapter)
    assert oda.csduids == configured_csduids(config)


def test_removed_federal_source_is_unregistered() -> None:
    config = load_ingestion_config()
    _sync(config)
    reduced = copy.deepcopy(config)
    removed = reduced.federal_sources.pop()
    _sync(reduced)

    registry = registered_adapters()
    assert removed.source_id not in registry
    assert set(registry) == set(BUILTIN_TABLES) - {removed.source_id}


def test_list_sources_discovers_builtins(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = main(["--list-sources"], environ={}, adapters=None, config=None, settings=None)

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert {source["source_id"]: source["table"] for source in payload["sources"]} == (
        BUILTIN_TABLES
    )


def test_list_sources_with_disabled_city_omits_it(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    disabled_id = "brampton_building_permits"
    cities = yaml.safe_load(DEFAULT_CITIES_PATH.read_text(encoding="utf-8"))
    next(city for city in cities["cities"] if city["source_id"] == disabled_id)["enabled"] = False
    disabled_cities_path = tmp_path / "cities.yaml"
    disabled_cities_path.write_text(
        yaml.safe_dump(cities, sort_keys=False),
        encoding="utf-8",
    )
    disabled_config = load_ingestion_config(cities_path=disabled_cities_path)

    first_exit = main(
        ["--list-sources"],
        environ={},
        adapters=None,
        config=load_ingestion_config(),
        settings=None,
    )
    first_payload = json.loads(capsys.readouterr().out)
    assert first_exit == 0
    assert disabled_id in {source["source_id"] for source in first_payload["sources"]}

    second_exit = main(
        ["--list-sources"],
        environ={},
        adapters=None,
        config=disabled_config,
        settings=None,
    )
    second_payload = json.loads(capsys.readouterr().out)
    source_ids = {source["source_id"] for source in second_payload["sources"]}
    assert second_exit == 0
    assert disabled_id not in source_ids
    assert source_ids == set(BUILTIN_TABLES) - {disabled_id}


def test_list_sources_with_explicit_adapters_does_not_register_builtins(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = main(
        ["--list-sources"],
        environ={},
        adapters={"stub": rows_adapter("stub", [{"a": "1"}])},
        config=load_ingestion_config(),
        settings=None,
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert [source["source_id"] for source in payload["sources"]] == ["stub"]
    assert registered_adapters() == {}


def test_list_sources_survives_corrupt_env_file_with_builtins(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env_file = tmp_path / "corrupt.env"
    env_file.write_bytes(b"\xff\xfe")
    monkeypatch.setenv("CANADIAN_BUILDINGS_ENV_FILE", str(env_file))

    exit_code = main(["--list-sources"], environ=None, adapters=None, config=None, settings=None)

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert set(EXPECTED_TABLES) <= {source["source_id"] for source in payload["sources"]}


def test_offline_cli_runs_all_builtins(
    settings: LakehouseSettings,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    catalog = FakeCatalog()
    exit_code = _run_cli(
        ["--offline", "--pipelines-dir", str(tmp_path / "state")],
        settings,
        catalog,
        tmp_path,
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert [result["status"] for result in payload["results"]] == ["succeeded"] * len(
        BUILTIN_TABLES
    )
    assert {result["source_id"]: result["table"] for result in payload["results"]} == (
        BUILTIN_TABLES
    )
    for table_name in BUILTIN_TABLES.values():
        table = catalog.tables[f"{INGEST_NAMESPACE}.{table_name}"]
        assert sum(appended.num_rows for appended in table.appended) == 3
        assert {
            value
            for appended in table.appended
            for value in appended.column("_data_origin").to_pylist()
        } == {"synthetic"}


def test_use_fixtures_true_cli_runs_all_builtins(
    settings: LakehouseSettings,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    catalog = FakeCatalog()
    exit_code = _run_cli(
        ["--pipelines-dir", str(tmp_path / "state")],
        settings,
        catalog,
        tmp_path,
        environ={"XDG_CACHE_HOME": str(tmp_path), "USE_FIXTURES": "true"},
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert [result["status"] for result in payload["results"]] == ["succeeded"] * len(
        BUILTIN_TABLES
    )
    assert set(catalog.tables) == {
        f"{INGEST_NAMESPACE}.{table_name}" for table_name in BUILTIN_TABLES.values()
    }


def test_offline_cli_never_constructs_http_or_landing(
    settings: LakehouseSettings,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def raising(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("offline runs must not construct HTTP or landing clients")

    exit_code = _run_cli(
        ["--offline", "--pipelines-dir", str(tmp_path / "state")],
        settings,
        FakeCatalog(),
        tmp_path,
        http_factory=raising,
        landing_factory=raising,
    )

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "fixtures"
