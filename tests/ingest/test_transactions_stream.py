"""Stream mode: batching, offset commit ordering, and broker failures."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from confluent_kafka import KafkaError
from tests.ingest.transactions_fakes import (
    FakeConsumer,
    FakeKafkaError,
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


def _valid(value: str = "tx-test-0001") -> FakeMessage:
    return FakeMessage(json.dumps(_event(transaction_id=value)).encode("utf-8"))


def _main(
    argv: list[str],
    catalog: FakeTransactionCatalog,
    consumer: FakeConsumer | None,
    settings: LakehouseSettings,
    *,
    consumer_factory: Any = None,
) -> int:
    return main(
        argv,
        environ={},
        settings=settings,
        streaming_settings=StreamingSettings(),
        catalog_factory=lambda _: as_catalog(catalog),
        consumer_factory=(
            consumer_factory
            if consumer_factory is not None
            else (lambda _: consumer if consumer is not None else FakeConsumer([]))
        ),
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: "batch-run",
    )


def test_stream_commits_offsets_after_both_writes(
    settings: LakehouseSettings,
    capsys: Any,
) -> None:
    events: list[str] = []
    catalog = FakeTransactionCatalog(events=events)
    consumer = FakeConsumer(
        [
            _valid(),
            FakeMessage(None, error=FakeKafkaError(KafkaError._PARTITION_EOF)),
            FakeMessage(None),
            None,
        ],
        events=events,
    )

    exit_code = _main(["--mode", "stream", "--batch-size", "10"], catalog, consumer, settings)

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.err == ""
    assert consumer.subscriptions == [["property_transactions"]]
    assert consumer.commits == [False]
    assert events == ["pass_append", "dlq_append", "commit"]
    assert len(pass_table(catalog).appended[0]) == 1
    assert len(dlq_table(catalog).appended[0]) == 1
    dlq = dlq_table(catalog).appended[0]
    assert dlq.column("_source_id").to_pylist() == ["producer_stream"]
    assert dlq.column("_data_origin").to_pylist() == ["synthetic"]
    payload = json.loads(captured.out)
    assert payload["schema_version"] == 1
    assert payload["mode"] == "stream"
    assert payload["received"] == 2
    assert payload["committed"] == 1
    assert payload["quarantined"] == 1
    assert payload["offsets_committed"] is True
    assert payload["status"] == "succeeded"
    assert payload["error"] is None


def test_pass_append_failure_does_not_commit_offsets(
    settings: LakehouseSettings,
    capsys: Any,
) -> None:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()
    catalog = FakeTransactionCatalog()
    ensure_transaction_tables(as_catalog(catalog), settings=settings)
    pass_table(catalog).fail_append = RuntimeError(f"pass failed {secret}")
    consumer = FakeConsumer([_valid(), None])

    exit_code = _main(["--mode", "stream"], catalog, consumer, settings)

    captured = capsys.readouterr()
    assert exit_code == 1
    assert consumer.commits == []
    assert dlq_table(catalog).appended == []
    assert secret not in captured.out
    assert secret not in captured.err
    assert "***" in captured.err
    payload = json.loads(captured.out)
    assert payload["status"] == "failed"
    assert payload["offsets_committed"] is False
    assert "***" in payload["error"]


def test_dlq_append_failure_does_not_commit_offsets(
    settings: LakehouseSettings,
    capsys: Any,
) -> None:
    catalog = FakeTransactionCatalog()
    ensure_transaction_tables(as_catalog(catalog), settings=settings)
    dlq_table(catalog).fail_append = RuntimeError("dlq failed")
    consumer = FakeConsumer([_valid(), FakeMessage(b"{bad"), None])

    exit_code = _main(["--mode", "stream"], catalog, consumer, settings)

    captured = capsys.readouterr()
    assert exit_code == 1
    assert consumer.commits == []
    assert len(pass_table(catalog).appended[0]) == 1
    assert dlq_table(catalog).appended == []
    assert "dlq failed" in captured.err
    payload = json.loads(captured.out)
    assert payload["status"] == "failed"
    assert payload["offsets_committed"] is False


def test_partition_eof_is_ignored(
    settings: LakehouseSettings,
    capsys: Any,
) -> None:
    catalog = FakeTransactionCatalog()
    consumer = FakeConsumer(
        [
            FakeMessage(None, error=FakeKafkaError(KafkaError._PARTITION_EOF)),
            None,
        ]
    )

    exit_code = _main(["--mode", "stream"], catalog, consumer, settings)

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.err == ""
    assert consumer.commits == []
    assert pass_table(catalog).appended == []
    assert dlq_table(catalog).appended == []
    payload = json.loads(captured.out)
    assert payload["received"] == 0
    assert payload["status"] == "succeeded"


def test_max_messages_and_batch_size_bound_the_run(
    settings: LakehouseSettings,
    capsys: Any,
) -> None:
    catalog = FakeTransactionCatalog()
    consumer = FakeConsumer([_valid("tx-1"), _valid("tx-2"), _valid("tx-3"), None])

    exit_code = _main(
        ["--mode", "stream", "--batch-size", "2", "--max-messages", "3"],
        catalog,
        consumer,
        settings,
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert consumer.commits == [False, False]
    appended = pass_table(catalog).appended
    assert [len(batch) for batch in appended] == [2, 1]
    payload = json.loads(captured.out)
    assert payload["received"] == 3
    assert payload["committed"] == 3


def test_idle_timeout_with_no_messages_exits_zero(
    settings: LakehouseSettings,
    capsys: Any,
) -> None:
    catalog = FakeTransactionCatalog()
    consumer = FakeConsumer([None])

    exit_code = _main(["--mode", "stream"], catalog, consumer, settings)

    captured = capsys.readouterr()
    assert exit_code == 0
    assert consumer.commits == []
    assert json.loads(captured.out)["received"] == 0


def test_broker_poll_error_exits_one_without_commit(
    settings: LakehouseSettings,
    capsys: Any,
) -> None:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()
    catalog = FakeTransactionCatalog()
    consumer = FakeConsumer([])
    consumer.fail_poll = RuntimeError(f"broker failed {secret}")

    exit_code = _main(["--mode", "stream"], catalog, consumer, settings)

    captured = capsys.readouterr()
    assert exit_code == 1
    assert consumer.commits == []
    assert secret not in captured.out
    assert secret not in captured.err
    assert "***" in captured.err
    assert json.loads(captured.out)["status"] == "failed"


def test_non_eof_message_error_exits_one_without_commit(
    settings: LakehouseSettings,
    capsys: Any,
) -> None:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()
    catalog = FakeTransactionCatalog()
    consumer = FakeConsumer(
        [FakeMessage(None, error=FakeKafkaError(123, text=f"boom {secret}")), None]
    )

    exit_code = _main(["--mode", "stream"], catalog, consumer, settings)

    captured = capsys.readouterr()
    assert exit_code == 1
    assert consumer.commits == []
    assert secret not in captured.out
    assert secret not in captured.err
    assert "***" in captured.err


def test_commit_failure_exits_one(
    settings: LakehouseSettings,
    capsys: Any,
) -> None:
    catalog = FakeTransactionCatalog()
    consumer = FakeConsumer([_valid(), None])
    consumer.fail_commit = RuntimeError("commit failed")

    exit_code = _main(["--mode", "stream"], catalog, consumer, settings)

    captured = capsys.readouterr()
    assert exit_code == 1
    assert consumer.commits == []
    assert json.loads(captured.out)["status"] == "failed"
    assert "commit failed" in captured.err


def test_consumer_construction_failure_exits_one_with_summary(
    settings: LakehouseSettings,
    capsys: Any,
) -> None:
    catalog = FakeTransactionCatalog()

    def raising(_: StreamingSettings) -> FakeConsumer:
        raise RuntimeError("consumer construction failed")

    exit_code = _main(
        ["--mode", "stream"],
        catalog,
        None,
        settings,
        consumer_factory=raising,
    )

    captured = capsys.readouterr()
    assert exit_code == 1
    assert catalog.tables[PASS_IDENTIFIER].appended == []
    assert catalog.tables[DLQ_IDENTIFIER].appended == []
    payload = json.loads(captured.out)
    assert payload["status"] == "failed"
    assert payload["error"] is not None
    assert "consumer construction failed" in captured.err


def test_subscribe_failure_exits_one_without_commit(
    settings: LakehouseSettings,
    capsys: Any,
) -> None:
    catalog = FakeTransactionCatalog()
    consumer = FakeConsumer([_valid(), None])
    consumer.fail_subscribe = RuntimeError("subscribe failed")

    exit_code = _main(["--mode", "stream"], catalog, consumer, settings)

    captured = capsys.readouterr()
    assert exit_code == 1
    assert consumer.commits == []
    assert "subscribe failed" in captured.err
    assert json.loads(captured.out)["status"] == "failed"
