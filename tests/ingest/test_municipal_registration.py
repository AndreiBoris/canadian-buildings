"""Built-in municipal registration and CLI discovery/offline execution."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from tests.ingest.fakes import FakeCatalog, rows_adapter

from canadian_buildings.config import load_ingestion_config
from canadian_buildings.config.models import ArcgisCity
from canadian_buildings.ingest.cli import main
from canadian_buildings.ingest.errors import IngestConfigError
from canadian_buildings.ingest.iceberg_destination import (
    INGEST_NAMESPACE,
    build_raw_iceberg_destination,
)
from canadian_buildings.ingest.municipal import register_builtin_adapters
from canadian_buildings.ingest.registry import register_adapter, registered_adapters
from canadian_buildings.lakehouse.settings import LakehouseSettings

FIXED_TIME = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
BATCH = "batch-fixed"
EXPECTED_TABLES = {
    "toronto_building_permits": "toronto_permits_raw",
    "brampton_building_permits": "brampton_permits_raw",
    "kitchener_building_permits": "kitchener_permits_raw",
}
# #100 adds the federal StatCan adapters to the built-in set, so CLI discovery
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


def test_load_ingestion_config_does_not_register_builtins() -> None:
    load_ingestion_config()

    assert registered_adapters() == {}


def test_register_builtin_adapters_is_idempotent() -> None:
    config = load_ingestion_config()

    register_builtin_adapters(config)
    register_builtin_adapters(config)

    adapters = registered_adapters()
    assert set(adapters) == set(EXPECTED_TABLES)
    assert {source_id: adapter.spec().table_name for source_id, adapter in adapters.items()} == (
        EXPECTED_TABLES
    )


def test_conflicting_adapter_fails_closed() -> None:
    config = load_ingestion_config()
    register_adapter(rows_adapter("toronto_building_permits", [{"a": "1"}]))

    with pytest.raises(IngestConfigError, match="different configuration"):
        register_builtin_adapters(config)


def test_conflict_on_later_city_does_not_partially_register() -> None:
    config = load_ingestion_config()
    register_adapter(rows_adapter("kitchener_building_permits", [{"a": "1"}]))
    before = registered_adapters()

    with pytest.raises(IngestConfigError, match="different configuration"):
        register_builtin_adapters(config)

    assert registered_adapters() == before
    assert set(registered_adapters()) == {"kitchener_building_permits"}


def test_changed_city_config_fails_closed() -> None:
    config = load_ingestion_config()
    register_builtin_adapters(config)
    changed = copy.deepcopy(config)
    brampton = next(
        city for city in changed.cities if city.source_id == "brampton_building_permits"
    )
    assert isinstance(brampton, ArcgisCity)
    brampton.pagination.max_record_count += 1

    with pytest.raises(IngestConfigError, match="different configuration"):
        register_builtin_adapters(changed)


def test_list_sources_discovers_builtins(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = main(["--list-sources"], environ={}, adapters=None, config=None, settings=None)

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert {source["source_id"]: source["table"] for source in payload["sources"]} == (
        BUILTIN_TABLES
    )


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
