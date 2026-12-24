"""CLI contract: exit codes, summary JSON, mode precedence, and no repo state."""

from __future__ import annotations

import json
import logging
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from dlt.common.runtime import run_context
from tests.ingest.fakes import FakeCatalog, StubAdapter, failing_adapter, rows_adapter

from canadian_buildings.config import load_ingestion_config
from canadian_buildings.ingest import iceberg_destination
from canadian_buildings.ingest.cli import main
from canadian_buildings.ingest.iceberg_destination import (
    INGEST_NAMESPACE,
    build_raw_iceberg_destination,
)
from canadian_buildings.ingest.registry import register_adapter, registered_adapters
from canadian_buildings.lakehouse.settings import LakehouseSettings

FIXED_TIME = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


def _destination_factory(catalog: FakeCatalog):
    return lambda settings, namespace: build_raw_iceberg_destination(
        settings,
        namespace,
        catalog_factory=cast(Any, lambda _: catalog),
    )


def _main(
    argv: list[str],
    settings: LakehouseSettings,
    catalog: FakeCatalog,
    tmp_path: Path,
    adapters: dict[str, StubAdapter],
    *,
    environ: dict[str, str] | None = None,
) -> int:
    return main(
        argv,
        environ=environ
        if environ is not None
        else {"XDG_CACHE_HOME": str(tmp_path), "APP_USER_AGENT": "test-agent"},
        adapters=adapters,
        config=load_ingestion_config(),
        settings=settings,
        destination_factory=_destination_factory(catalog),
        transport=httpx.MockTransport(lambda request: httpx.Response(200)),
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: "batch-fixed",
        sleep=lambda _: None,
    )


def test_cli_writes_selected_source_and_prints_json(
    settings: LakehouseSettings,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    catalog = FakeCatalog()
    adapters = {
        "first": rows_adapter("first", [{"a": "1"}], table_name="first_raw"),
        "second": rows_adapter("second", [{"a": "2"}], table_name="second_raw"),
    }

    exit_code = _main(
        ["--offline", "--source", "second"],
        settings,
        catalog,
        tmp_path,
        adapters,
    )

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert exit_code == 0
    assert captured.err == ""
    assert [result["source_id"] for result in payload["results"]] == ["second"]
    assert set(catalog.tables) == {f"{INGEST_NAMESPACE}.second_raw"}


def test_cli_exits_nonzero_and_reports_failures(
    settings: LakehouseSettings,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()
    catalog = FakeCatalog()
    adapters = {
        "healthy": rows_adapter("healthy", [{"a": "1"}], table_name="healthy_raw"),
        "broken": failing_adapter("broken", RuntimeError(f"portal rejected {secret}")),
    }

    exit_code = _main(["--offline"], settings, catalog, tmp_path, adapters)

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert exit_code == 1
    statuses = {result["source_id"]: result["status"] for result in payload["results"]}
    assert statuses == {"broken": "failed", "healthy": "succeeded"}
    assert f"{INGEST_NAMESPACE}.healthy_raw" in catalog.tables
    assert secret not in captured.out
    assert secret not in captured.err
    broken = next(result for result in payload["results"] if result["source_id"] == "broken")
    assert "***" in broken["error"]


def test_offline_overrides_use_fixtures_false(
    settings: LakehouseSettings,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    catalog = FakeCatalog()
    adapter = rows_adapter("offline_source", [{"a": "1"}])

    exit_code = _main(
        ["--offline"],
        settings,
        catalog,
        tmp_path,
        {"offline_source": adapter},
        environ={
            "XDG_CACHE_HOME": str(tmp_path),
            "USE_FIXTURES": "false",
        },
    )

    capsys.readouterr()
    assert exit_code == 0
    assert adapter.seen[0].offline is True
    assert adapter.seen[0].http is None


def test_use_fixtures_true_without_the_flag(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    catalog = FakeCatalog()
    adapter = rows_adapter("fixture_env_source", [{"a": "1"}])

    exit_code = _main(
        [],
        settings,
        catalog,
        tmp_path,
        {"fixture_env_source": adapter},
        environ={"XDG_CACHE_HOME": str(tmp_path), "USE_FIXTURES": "true"},
    )

    assert exit_code == 0
    assert adapter.seen[0].offline is True


def test_use_fixtures_false_runs_live_without_the_flag(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    catalog = FakeCatalog()
    adapter = rows_adapter("live_env_source", [{"a": "1"}])

    exit_code = _main(
        [],
        settings,
        catalog,
        tmp_path,
        {"live_env_source": adapter},
        environ={
            "XDG_CACHE_HOME": str(tmp_path),
            "USE_FIXTURES": "false",
            "APP_USER_AGENT": "test-agent",
        },
    )

    assert exit_code == 0
    assert adapter.seen[0].offline is False
    assert adapter.seen[0].http is not None


def test_invalid_use_fixtures_exits_2_in_live_mode(
    settings: LakehouseSettings,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = _main(
        [],
        settings,
        FakeCatalog(),
        tmp_path,
        {"source": rows_adapter("source", [{"a": "1"}])},
        environ={"XDG_CACHE_HOME": str(tmp_path), "USE_FIXTURES": "maybe"},
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "USE_FIXTURES" in captured.err


def test_offline_succeeds_without_a_user_agent(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    catalog = FakeCatalog()

    exit_code = _main(
        ["--offline"],
        settings,
        catalog,
        tmp_path,
        {"source": rows_adapter("source", [{"a": "1"}])},
        environ={"XDG_CACHE_HOME": str(tmp_path)},
    )

    assert exit_code == 0
    assert f"{INGEST_NAMESPACE}.permits_raw" in catalog.tables


def test_live_mode_without_user_agent_exits_2(
    settings: LakehouseSettings,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    catalog = FakeCatalog()

    exit_code = _main(
        [],
        settings,
        catalog,
        tmp_path,
        {"source": rows_adapter("source", [{"a": "1"}])},
        environ={"XDG_CACHE_HOME": str(tmp_path), "USE_FIXTURES": "false"},
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "APP_USER_AGENT" in captured.err
    assert catalog.tables == {}


def test_env_file_supplies_user_agent_and_live_mode(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env_file = tmp_path / "cli.env"
    env_file.write_text(
        "APP_USER_AGENT=canadian-buildings-env-file/1.0\nUSE_FIXTURES=false\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("APP_USER_AGENT", raising=False)
    monkeypatch.delenv("USE_FIXTURES", raising=False)
    monkeypatch.setenv("CANADIAN_BUILDINGS_ENV_FILE", str(env_file))
    catalog = FakeCatalog()
    adapter = rows_adapter("env_live_source", [{"a": "1"}])

    exit_code = main(
        ["--pipelines-dir", str(tmp_path / "state"), "--source", "env_live_source"],
        environ=None,
        adapters={"env_live_source": adapter},
        config=load_ingestion_config(),
        settings=settings,
        destination_factory=_destination_factory(catalog),
        transport=httpx.MockTransport(lambda request: httpx.Response(200)),
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: "batch-fixed",
        sleep=lambda _: None,
    )

    capsys.readouterr()
    assert exit_code == 0
    assert adapter.seen[0].offline is False
    assert adapter.seen[0].http is not None
    assert f"{INGEST_NAMESPACE}.permits_raw" in catalog.tables


def test_corrupt_env_file_keeps_list_sources_working(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env_file = tmp_path / "corrupt.env"
    env_file.write_bytes(b"\xff\xfe")
    monkeypatch.setenv("CANADIAN_BUILDINGS_ENV_FILE", str(env_file))
    adapters = {"source": rows_adapter("source", [{"a": "1"}])}

    list_exit = main(
        ["--list-sources"],
        environ=None,
        adapters=adapters,
        config=load_ingestion_config(),
        settings=settings,
    )
    list_output = capsys.readouterr()
    assert list_exit == 0
    assert json.loads(list_output.out)["sources"][0]["source_id"] == "source"

    run_exit = main(
        ["--offline", "--pipelines-dir", str(tmp_path / "state")],
        environ=None,
        adapters=adapters,
        config=load_ingestion_config(),
        settings=settings,
    )
    run_output = capsys.readouterr()
    assert run_exit == 2
    assert run_output.err.startswith("error:")
    assert "utf-8" in run_output.err.lower()


def test_unknown_source_exits_2(
    settings: LakehouseSettings,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    catalog = FakeCatalog()

    exit_code = _main(
        ["--offline", "--source", "missing"],
        settings,
        catalog,
        tmp_path,
        {"known": rows_adapter("known", [{"a": "1"}])},
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "unknown source" in captured.err
    assert "known" in captured.err
    assert catalog.tables == {}


def test_empty_registry_exits_2(
    settings: LakehouseSettings,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = _main(["--offline"], settings, FakeCatalog(), tmp_path, {})

    assert exit_code == 2
    assert "no source ingest adapters" in capsys.readouterr().err


def test_in_repo_pipelines_dir_exits_2(
    settings: LakehouseSettings,
    tmp_path: Path,
    repo_root: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = _main(
        ["--offline", "--pipelines-dir", str(repo_root / "dlt-state")],
        settings,
        FakeCatalog(),
        tmp_path,
        {"source": rows_adapter("source", [{"a": "1"}])},
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "outside the repository" in captured.err


def test_list_sources_prints_json(
    settings: LakehouseSettings,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = _main(
        ["--list-sources"],
        settings,
        FakeCatalog(),
        tmp_path,
        {"alpha": rows_adapter("alpha", [], table_name="alpha_raw")},
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert payload["sources"] == [
        {
            "source_id": "alpha",
            "source_url": "https://example.invalid/permits.csv",
            "table": "alpha_raw",
        }
    ]


def test_explicit_adapters_run_never_mutates_registry(
    settings: LakehouseSettings,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sentinel = rows_adapter("registry_sentinel", [{"a": "1"}])
    register_adapter(sentinel)

    exit_code = _main(
        ["--offline"],
        settings,
        FakeCatalog(),
        tmp_path,
        {"source": rows_adapter("source", [{"a": "1"}])},
    )

    capsys.readouterr()
    assert exit_code == 0
    assert registered_adapters() == {"registry_sentinel": sentinel}


def test_cli_leaves_no_repo_state(
    settings: LakehouseSettings,
    tmp_path: Path,
    repo_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Remove the autouse fixture's safe values so a production regression in
    # state isolation or telemetry cannot be masked by the test harness.
    for key in ("DLT_DATA_DIR", "DLT_PROJECT_DIR", "DLT_LOCAL_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("RUNTIME__DLTHUB_TELEMETRY", "true")
    run_context.active().reset_config()
    before = _git_status(repo_root)

    exit_code = _main(
        ["--offline"],
        settings,
        FakeCatalog(),
        tmp_path,
        {"source": rows_adapter("source", [{"a": "1"}])},
        environ={"XDG_CACHE_HOME": str(tmp_path)},
    )

    capsys.readouterr()
    assert exit_code == 0
    assert _git_status(repo_root) == before
    assert not (repo_root / ".dlt").exists()
    assert os.environ["RUNTIME__DLTHUB_TELEMETRY"] == "false"
    assert Path(run_context.active().data_dir) == (
        tmp_path / "canadian-buildings" / "dlt-pipelines" / ".dlt-data"
    )


def test_secrets_never_reach_stderr_or_pipeline_state(
    settings: LakehouseSettings,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()
    pipelines_dir = tmp_path / "state"
    caplog.set_level(logging.DEBUG)

    exit_code = _main(
        ["--offline", "--pipelines-dir", str(pipelines_dir)],
        settings,
        FakeCatalog(),
        tmp_path,
        {"broken": failing_adapter("broken", RuntimeError(f"portal rejected {secret}"))},
    )

    captured = capsys.readouterr()
    assert exit_code == 1
    assert secret not in captured.out
    assert secret not in captured.err
    assert secret not in caplog.text
    for path in pipelines_dir.rglob("*"):
        if path.is_file():
            assert secret not in path.read_bytes().decode("utf-8", errors="ignore")


def test_poisoned_iceberg_append_is_redacted_through_main(
    settings: LakehouseSettings,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()
    pipelines_dir = tmp_path / "state"
    caplog.set_level(logging.DEBUG)

    class PoisonedCatalog(FakeCatalog):
        def create_table(self, identifier: str, schema: Any) -> Any:
            table = super().create_table(identifier, schema)
            table.fail_append = RuntimeError(f"lakekeeper rejected {secret}")
            return table

    exit_code = _main(
        ["--offline", "--pipelines-dir", str(pipelines_dir)],
        settings,
        PoisonedCatalog(),
        tmp_path,
        {"source": rows_adapter("source", [{"a": "1"}])},
    )

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert exit_code == 1
    assert payload["results"][0]["status"] == "failed"
    assert secret not in captured.out
    assert secret not in captured.err
    assert secret not in caplog.text
    for path in pipelines_dir.rglob("*"):
        if path.is_file():
            assert secret not in path.read_bytes().decode("utf-8", errors="ignore")


def test_settings_load_from_env_file_when_none(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env_file = tmp_path / "infra.env"
    env_file.write_text(
        "\n".join(
            [
                "LANDING_RW_ACCESS_KEY_ID=GK" + "a" * 24,
                "LANDING_RW_SECRET_ACCESS_KEY=landing-file-secret",
                "WAREHOUSE_RW_ACCESS_KEY_ID=GK" + "b" * 24,
                "WAREHOUSE_RW_SECRET_ACCESS_KEY=warehouse-file-secret",
                "SERVING_RW_ACCESS_KEY_ID=GK" + "c" * 24,
                "SERVING_RW_SECRET_ACCESS_KEY=serving-file-secret",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    for key in (
        "LANDING_RW_ACCESS_KEY_ID",
        "LANDING_RW_SECRET_ACCESS_KEY",
        "WAREHOUSE_RW_ACCESS_KEY_ID",
        "WAREHOUSE_RW_SECRET_ACCESS_KEY",
        "SERVING_RW_ACCESS_KEY_ID",
        "SERVING_RW_SECRET_ACCESS_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CANADIAN_BUILDINGS_ENV_FILE", str(env_file))
    catalog = FakeCatalog()
    captured: list[LakehouseSettings] = []

    def factory(resolved: LakehouseSettings, namespace: str) -> Any:
        captured.append(resolved)
        return iceberg_destination.build_raw_iceberg_destination(
            resolved, namespace, catalog_factory=cast(Any, lambda _: catalog)
        )

    exit_code = main(
        ["--offline", "--pipelines-dir", str(tmp_path / "state"), "--source", "source"],
        environ=None,
        adapters={"source": rows_adapter("source", [{"a": "1"}])},
        config=load_ingestion_config(),
        settings=None,
        destination_factory=factory,
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: "batch-fixed",
        sleep=lambda _: None,
    )

    capsys.readouterr()
    assert exit_code == 0
    assert captured[0].warehouse_rw.access_key_id == "GK" + "b" * 24
    assert captured[0].warehouse_rw.secret_access_key.get_secret_value() == "warehouse-file-secret"


def _git_status(repo_root: Path) -> str:
    result = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout
