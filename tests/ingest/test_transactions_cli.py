"""CLI modes, exit codes, summary shape, and output redaction."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from tests.ingest.transactions_fakes import (
    FakeConsumer,
    FakeMessage,
    FakeTransactionCatalog,
    as_catalog,
    dlq_table,
    pass_table,
)

from canadian_buildings.ingest.transactions.cli import main
from canadian_buildings.ingest.transactions.schemas import (
    DLQ_IDENTIFIER,
    PASS_IDENTIFIER,
    ensure_transaction_tables,
)
from canadian_buildings.ingest.transactions.sources import ParquetInput
from canadian_buildings.lakehouse.settings import LakehouseSettings
from canadian_buildings.streaming.settings import StreamingSettings

FIXED_TIME = datetime(2026, 1, 15, 12, 0, 0, 123456, tzinfo=UTC)


def _event(**overrides: Any) -> dict[str, Any]:
    event: dict[str, Any] = {
        "transaction_id": "tx-test-0001",
        "odb_id": "00000000000000000000000000000001",
        "owner_id": "owner-fixture-0001",
        "status": "LISTED",
        "sale_price_cad": 500000,
        "event_ts": None,
        "grantors": [{"name": "Example Holdings Inc.", "ownership_pct": 100.0}],
        "grantees": [],
        "encumbrances": [],
        "deed_covenants_or_notes": None,
        "_data_origin": "synthetic",
        "_source_id": "producer_stream",
        "_batch_id": "batch-fixture-0001",
    }
    event.update(overrides)
    return event


def _main(
    argv: list[str],
    catalog: FakeTransactionCatalog,
    settings: LakehouseSettings,
    *,
    environ: dict[str, str] | None = None,
    consumer_factory: Any = None,
    fixtures_root: Path | None = None,
) -> int:
    return main(
        argv,
        environ={} if environ is None else environ,
        settings=settings,
        catalog_factory=lambda _: as_catalog(catalog),
        consumer_factory=consumer_factory,
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: "batch-run",
        fixtures_root=fixtures_root,
    )


def _write_parquet(path: Path, rows: list[dict[str, Any]]) -> None:
    pq.write_table(pa.Table.from_pylist(rows), path, compression="ZSTD")


def test_offline_reads_committed_fixture(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    catalog = FakeTransactionCatalog()

    def fail_consumer(_: Any) -> Any:
        raise AssertionError("offline mode must not construct a Kafka consumer")

    exit_code = _main(
        ["--offline"],
        catalog,
        settings,
        environ={"USE_FIXTURES": "false"},
        consumer_factory=fail_consumer,
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.err == ""
    assert len(pass_table(catalog).appended[0]) == 4
    assert dlq_table(catalog).appended == []
    payload = json.loads(captured.out)
    assert payload["schema_version"] == 1
    assert payload["mode"] == "offline"
    assert payload["received"] == 4
    assert payload["committed"] == 4
    assert payload["quarantined"] == 0
    assert payload["offsets_committed"] is False
    assert payload["status"] == "succeeded"


def test_use_fixtures_true_selects_offline_without_mode(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    catalog = FakeTransactionCatalog()

    exit_code = _main([], catalog, settings, environ={"USE_FIXTURES": "true"})

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "offline"
    assert len(pass_table(catalog).appended[0]) == 4


def test_offline_overrides_use_fixtures_false(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    catalog = FakeTransactionCatalog()

    exit_code = _main(
        ["--offline"],
        catalog,
        settings,
        environ={"USE_FIXTURES": "false"},
    )

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "offline"


def test_missing_mode_exits_two(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    catalog = FakeTransactionCatalog()

    exit_code = _main([], catalog, settings, environ={})

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "choose --mode" in captured.err
    assert catalog.created == []
    assert captured.out == ""


def test_offline_with_mode_exits_two(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    catalog = FakeTransactionCatalog()

    exit_code = _main(["--offline", "--mode", "stream"], catalog, settings)

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "cannot be combined" in captured.err
    assert catalog.created == []


def test_input_with_stream_mode_exits_two(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    catalog = FakeTransactionCatalog()

    exit_code = _main(
        ["--mode", "stream", "--input", str(tmp_path / "seed.parquet")],
        catalog,
        settings,
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "--input is only valid" in captured.err
    assert catalog.created == []


@pytest.mark.parametrize(
    ("argv", "match"),
    [
        (["--mode", "stream", "--batch-size", "0"], "--batch-size"),
        (["--mode", "stream", "--max-messages", "0"], "--max-messages"),
        (["--mode", "stream", "--idle-timeout", "0"], "--idle-timeout"),
        (["--mode", "stream", "--idle-timeout", "nan"], "--idle-timeout"),
        (["--mode", "stream", "--idle-timeout", "inf"], "--idle-timeout"),
    ],
)
def test_invalid_bounds_exit_two(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    match: str,
) -> None:
    catalog = FakeTransactionCatalog()

    exit_code = _main(argv, catalog, settings)

    captured = capsys.readouterr()
    assert exit_code == 2
    assert match in captured.err
    assert catalog.created == []


def test_backfill_reads_zstd_parquet(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    path = tmp_path / "seed.parquet"
    _write_parquet(
        path,
        [
            _event(
                transaction_id="tx-valid",
                event_ts="2026-02-01T00:00:00Z",
                grantees=[
                    {
                        "name": "Alex Example",
                        "ownership_pct": 60.0,
                        "email": "alex@example.invalid",
                    },
                    {
                        "name": "Jordan Sample",
                        "ownership_pct": 40.0,
                        "email": "jordan@example.invalid",
                    },
                ],
                encumbrances=[
                    {
                        "type": "mortgage",
                        "holder": "Example Bank Inc.",
                        "amount_cad": 250000,
                    }
                ],
            ),
            _event(
                transaction_id="tx-invalid",
                sale_price_cad=-1,
                event_ts="2026-03-01T00:00:00Z",
            ),
        ],
    )
    catalog = FakeTransactionCatalog()

    exit_code = _main(["--mode", "backfill", "--input", str(path)], catalog, settings)

    captured = capsys.readouterr()
    assert exit_code == 0
    pass_rows = pass_table(catalog).appended[0]
    assert len(pass_rows) == 1
    assert pass_rows.schema.field("event_ts").type == pa.timestamp("us", tz="UTC")
    assert pass_rows.column("event_ts").to_pylist() == [datetime(2026, 2, 1, tzinfo=UTC)]
    assert pass_rows.column("grantees").to_pylist()[0][0]["email"] == "alex@example.invalid"
    assert pass_rows.column("encumbrances").to_pylist()[0][0]["amount_cad"] == 250000
    dlq_rows = dlq_table(catalog).appended[0]
    assert len(dlq_rows) == 1
    assert dlq_rows.schema.field("_ingested_at").type == pa.timestamp("us", tz="UTC")
    assert dlq_rows.column("_ingested_at").to_pylist() == [FIXED_TIME]
    assert dlq_rows.column("error_type").to_pylist() == ["semantic_validation"]
    assert "2026-03-01T00:00:00Z" in dlq_rows.column("raw_payload").to_pylist()[0]
    payload = json.loads(captured.out)
    assert payload["mode"] == "backfill"
    assert payload["received"] == 2
    assert payload["committed"] == 1
    assert payload["quarantined"] == 1


def test_backfill_missing_input_exits_two(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    catalog = FakeTransactionCatalog()

    exit_code = _main(
        ["--mode", "backfill", "--input", str(tmp_path / "missing.parquet")],
        catalog,
        settings,
    )

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "does not exist" in captured.err
    assert catalog.created == []


def test_backfill_corrupt_input_exits_two(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    path = tmp_path / "corrupt.parquet"
    path.write_bytes(b"not a parquet file")
    catalog = FakeTransactionCatalog()

    exit_code = _main(["--mode", "backfill", "--input", str(path)], catalog, settings)

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "Parquet" in captured.err
    assert catalog.created == []


def test_backfill_max_messages_slices_oversized_batches(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    path = tmp_path / "seed.parquet"
    _write_parquet(
        path,
        [
            _event(transaction_id="tx-1"),
            _event(transaction_id="tx-2"),
            _event(transaction_id="tx-3"),
        ],
    )
    catalog = FakeTransactionCatalog()

    exit_code = _main(
        [
            "--mode",
            "backfill",
            "--input",
            str(path),
            "--batch-size",
            "10",
            "--max-messages",
            "2",
        ],
        catalog,
        settings,
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert len(pass_table(catalog).appended[0]) == 2
    payload = json.loads(captured.out)
    assert payload["received"] == 2
    assert payload["committed"] == 2


def test_offline_blank_line_and_trailing_newline(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    fixture = tmp_path / "transactions" / "property_transactions.jsonl"
    fixture.parent.mkdir(parents=True)
    fixture.write_text(
        "\n".join(
            [
                json.dumps(_event(transaction_id="tx-valid")),
                "",
                '{"transaction_id":',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    catalog = FakeTransactionCatalog()

    exit_code = _main(
        ["--offline"],
        catalog,
        settings,
        fixtures_root=tmp_path,
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert len(pass_table(catalog).appended[0]) == 1
    assert len(dlq_table(catalog).appended[0]) == 2
    dlq = dlq_table(catalog).appended[0]
    assert dlq.column("_source_id").to_pylist() == ["synthetic_fixture", "synthetic_fixture"]
    assert dlq.column("_data_origin").to_pylist() == ["synthetic", "synthetic"]
    payload = json.loads(captured.out)
    assert payload["received"] == 3
    assert payload["quarantined"] == 2


def test_offline_max_messages_slices_oversized_batches(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    fixture = tmp_path / "transactions" / "property_transactions.jsonl"
    fixture.parent.mkdir(parents=True)
    fixture.write_text(
        "\n".join(json.dumps(_event(transaction_id=f"tx-{index}")) for index in range(3)) + "\n",
        encoding="utf-8",
    )
    catalog = FakeTransactionCatalog()

    exit_code = _main(
        ["--offline", "--batch-size", "10", "--max-messages", "2"],
        catalog,
        settings,
        fixtures_root=tmp_path,
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert len(pass_table(catalog).appended[0]) == 2
    assert json.loads(captured.out)["received"] == 2


def test_catalog_open_failure_emits_failed_summary(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()

    def raising(_: LakehouseSettings) -> Any:
        raise RuntimeError(f"catalog unavailable {secret}")

    exit_code = main(
        ["--offline"],
        environ={"USE_FIXTURES": "true"},
        settings=settings,
        catalog_factory=raising,
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: "batch-run",
    )

    captured = capsys.readouterr()
    assert exit_code == 1
    payload = json.loads(captured.out)
    assert payload["status"] == "failed"
    assert payload["received"] == 0
    assert payload["committed"] == 0
    assert payload["quarantined"] == 0
    assert secret not in captured.out
    assert secret not in captured.err
    assert "***" in captured.err


def test_table_setup_failure_emits_failed_summary(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class FailingCatalog(FakeTransactionCatalog):
        def create_table_if_not_exists(self, identifier: str, schema: Any, **kwargs: Any) -> Any:
            raise RuntimeError("table setup failed")

    def fail_consumer(_: Any) -> Any:
        raise AssertionError("table setup failure must not construct a consumer")

    exit_code = main(
        ["--mode", "stream"],
        environ={},
        settings=settings,
        streaming_settings=StreamingSettings(),
        catalog_factory=lambda _: as_catalog(FailingCatalog()),
        consumer_factory=fail_consumer,
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: "batch-run",
    )

    captured = capsys.readouterr()
    assert exit_code == 1
    payload = json.loads(captured.out)
    assert payload["status"] == "failed"
    assert "table setup failed" in captured.err
    assert "table setup failed" in payload["error"]


def test_secret_and_pii_redacted_from_output_and_logs(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()
    catalog = FakeTransactionCatalog()
    ensure_transaction_tables(as_catalog(catalog), settings=settings)
    pass_table(catalog).fail_append = RuntimeError(
        f"boom {secret} owner-fixture-0001 alex.example@example.invalid Example Holdings Inc."
    )
    caplog.set_level(logging.DEBUG)

    exit_code = _main(["--offline"], catalog, settings)

    captured = capsys.readouterr()
    assert exit_code == 1
    for text in (captured.out, captured.err, caplog.text):
        assert secret not in text
        assert "owner-fixture-0001" not in text
        assert "alex.example@example.invalid" not in text
        assert "Example Holdings Inc." not in text
    assert "***" in captured.err
    payload = json.loads(captured.out)
    assert "***" in payload["error"]


def test_summary_is_counts_only(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    catalog = FakeTransactionCatalog()

    exit_code = _main(["--offline"], catalog, settings)

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert set(payload) == {
        "schema_version",
        "mode",
        "namespace",
        "batch_id",
        "received",
        "committed",
        "quarantined",
        "offsets_committed",
        "status",
        "error",
    }
    assert payload["namespace"] == "ingest_transactions"
    assert payload["batch_id"] == "batch-run"
    assert payload["error"] is None
    assert PASS_IDENTIFIER in catalog.tables
    assert DLQ_IDENTIFIER in catalog.tables


def test_backfill_uses_producer_backfill_fallback_provenance(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    path = tmp_path / "seed.parquet"
    _write_parquet(
        path,
        [
            _event(
                transaction_id="tx-bad-provenance",
                _source_id="   ",
                _data_origin="legacy",
            )
        ],
    )
    catalog = FakeTransactionCatalog()

    exit_code = _main(["--mode", "backfill", "--input", str(path)], catalog, settings)

    capsys.readouterr()
    assert exit_code == 0
    dlq = dlq_table(catalog).appended[0]
    assert dlq.column("_source_id").to_pylist() == ["producer_backfill"]
    assert dlq.column("_data_origin").to_pylist() == ["synthetic"]


def test_backfill_stops_before_reading_a_second_batch(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "multi-batch.parquet"
    _write_parquet(
        path,
        [
            _event(transaction_id="tx-1"),
            _event(transaction_id="tx-2"),
            _event(transaction_id="tx-3"),
            _event(transaction_id="tx-4"),
        ],
    )

    class TrackingParquetFile:
        def __init__(self, source: Path) -> None:
            self._file = pq.ParquetFile(source)
            self.batches_read = 0

        def iter_batches(self, *, batch_size: int) -> Any:
            for batch in self._file.iter_batches(batch_size=batch_size):
                self.batches_read += 1
                if self.batches_read > 1:
                    raise AssertionError("second Parquet batch was read")
                yield batch

    tracking = TrackingParquetFile(path)
    monkeypatch.setattr(
        "canadian_buildings.ingest.transactions.cli.open_parquet_input",
        lambda source: ParquetInput(file=cast(Any, tracking), name=source.name),
    )
    catalog = FakeTransactionCatalog()

    exit_code = _main(
        [
            "--mode",
            "backfill",
            "--input",
            str(path),
            "--batch-size",
            "2",
            "--max-messages",
            "2",
        ],
        catalog,
        settings,
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert tracking.batches_read == 1
    assert len(pass_table(catalog).appended[0]) == 2
    assert json.loads(captured.out)["received"] == 2


def test_dlq_failure_redacts_raw_payload_pii_and_secret(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()
    raw_payload = (
        '{"owner_id":"owner-fixture-0001","name":"Alex Example",'
        f'"email":"alex@example.invalid","secret":"{secret}"'
    )
    fixture = tmp_path / "transactions" / "property_transactions.jsonl"
    fixture.parent.mkdir(parents=True)
    fixture.write_text(raw_payload + "\n", encoding="utf-8")
    catalog = FakeTransactionCatalog()
    ensure_transaction_tables(as_catalog(catalog), settings=settings)
    dlq_table(catalog).fail_append = RuntimeError(f"cannot append {raw_payload}")

    exit_code = _main(["--offline"], catalog, settings, fixtures_root=tmp_path)

    captured = capsys.readouterr()
    assert exit_code == 1
    for text in (captured.out, captured.err):
        assert secret not in text
        assert raw_payload not in text
        assert "owner-fixture-0001" not in text
        assert "alex@example.invalid" not in text
    assert "***" in captured.err
    payload = json.loads(captured.out)
    assert "***" in payload["error"]


def test_settings_and_streaming_settings_resolve_from_env_file(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / "transactions-consumer.env"
    env_file.write_text(
        "\n".join(
            [
                "WAREHOUSE_RW_ACCESS_KEY_ID=env-warehouse-key",
                "WAREHOUSE_RW_SECRET_ACCESS_KEY=env-warehouse-secret",
                "LANDING_RW_ACCESS_KEY_ID=env-landing-key",
                "LANDING_RW_SECRET_ACCESS_KEY=env-landing-secret",
                "SERVING_RW_ACCESS_KEY_ID=env-serving-key",
                "SERVING_RW_SECRET_ACCESS_KEY=env-serving-secret",
                "STREAMING_KAFKA_BOOTSTRAP_SERVERS=127.0.0.1:19092",
                "STREAMING_CONSUMER_GROUP=env-file-group",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    for name in (
        "WAREHOUSE_RW_ACCESS_KEY_ID",
        "WAREHOUSE_RW_SECRET_ACCESS_KEY",
        "LANDING_RW_ACCESS_KEY_ID",
        "LANDING_RW_SECRET_ACCESS_KEY",
        "SERVING_RW_ACCESS_KEY_ID",
        "SERVING_RW_SECRET_ACCESS_KEY",
        "STREAMING_KAFKA_BOOTSTRAP_SERVERS",
        "STREAMING_CONSUMER_GROUP",
        "USE_FIXTURES",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CANADIAN_BUILDINGS_ENV_FILE", str(env_file))
    catalog = FakeTransactionCatalog()
    consumer = FakeConsumer([FakeMessage(json.dumps(_event()).encode("utf-8")), None])
    captured_settings: list[LakehouseSettings] = []

    def catalog_factory(resolved: LakehouseSettings) -> Any:
        captured_settings.append(resolved)
        return as_catalog(catalog)

    exit_code = main(
        ["--mode", "stream"],
        environ=None,
        settings=None,
        streaming_settings=None,
        catalog_factory=catalog_factory,
        consumer_factory=lambda _: consumer,
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: "batch-run",
    )

    capsys.readouterr()
    assert exit_code == 0
    assert captured_settings[0].warehouse_rw.access_key_id == "env-warehouse-key"
    assert consumer.subscriptions == [["property_transactions"]]


def test_explicit_backfill_overrides_use_fixtures_true(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    path = tmp_path / "seed.parquet"
    _write_parquet(path, [_event(transaction_id="tx-backfill")])
    catalog = FakeTransactionCatalog()

    exit_code = _main(
        ["--mode", "backfill", "--input", str(path)],
        catalog,
        settings,
        environ={"USE_FIXTURES": "true"},
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert json.loads(captured.out)["mode"] == "backfill"
    assert len(pass_table(catalog).appended[0]) == 1


def test_invalid_use_fixtures_without_offline_exits_two(
    settings: LakehouseSettings,
    capsys: pytest.CaptureFixture[str],
) -> None:
    catalog = FakeTransactionCatalog()

    exit_code = _main([], catalog, settings, environ={"USE_FIXTURES": "maybe"})

    captured = capsys.readouterr()
    assert exit_code == 2
    assert "USE_FIXTURES" in captured.err
    assert catalog.created == []
