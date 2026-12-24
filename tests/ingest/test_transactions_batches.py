"""Gateway routing and pass/DLQ commit behavior for transaction-stream batches."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from tests.ingest.transactions_fakes import (
    FakeTransactionCatalog,
    as_catalog,
    dlq_table,
    pass_table,
)

from canadian_buildings.contracts.gateway import GatewayContext
from canadian_buildings.ingest.transactions.batches import process_batch, split_batch
from canadian_buildings.ingest.transactions.errors import TransactionIngestError
from canadian_buildings.ingest.transactions.schemas import ensure_transaction_tables
from canadian_buildings.lakehouse.settings import LakehouseSettings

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


def _context() -> GatewayContext:
    return GatewayContext(
        batch_id="batch-run",
        source_id="producer_stream",
        data_origin="synthetic",
        ingested_at=FIXED_TIME,
    )


def _mixed_events() -> list[Any]:
    empty_optionals = _event(transaction_id="tx-empty")
    split_grantees = _event(
        transaction_id="tx-split",
        event_ts="2026-02-01T00:00:00Z",
        grantees=[
            {"name": "Alex Example", "ownership_pct": 60.0, "email": "alex@example.invalid"},
            {"name": "Jordan Sample", "ownership_pct": 40.0, "email": "jordan@example.invalid"},
        ],
        encumbrances=[{"type": "mortgage", "holder": "Example Bank Inc.", "amount_cad": None}],
    )
    return [
        json.dumps(empty_optionals).encode("utf-8"),
        b'{"transaction_id":',
        json.dumps(split_grantees).encode("utf-8"),
        b"\xff\xfe",
        None,
        json.dumps(_event(sale_price_cad=-1)).encode("utf-8"),
        json.dumps(
            _event(
                grantees=[
                    {
                        "name": "Alex Example",
                        "ownership_pct": 60.0,
                        "email": "alex@example.invalid",
                    },
                    {
                        "name": "Jordan Sample",
                        "ownership_pct": 30.0,
                        "email": "jordan@example.invalid",
                    },
                ]
            )
        ).encode("utf-8"),
        json.dumps(_event(sale_price_cad="INVALID_TYPE")).encode("utf-8"),
    ]


def test_mixed_batch_splits_valid_and_invalid_records() -> None:
    pass_rows, dlq_rows = split_batch(_mixed_events(), context=_context())

    assert [row.transaction_id for row in pass_rows] == ["tx-empty", "tx-split"]
    assert [row.error_type for row in dlq_rows] == [
        "malformed_json",
        "malformed_json",
        "malformed_json",
        "semantic_validation",
        "semantic_validation",
        "schema_validation",
    ]
    assert dlq_rows[0].raw_payload == '{"transaction_id":'
    assert dlq_rows[1].raw_payload == "\\xff\\xfe"
    assert dlq_rows[2].raw_payload == "null"
    assert dlq_rows[2].error_details[0].type == "json_invalid"
    assert dlq_rows[3].error_details[0].type == "greater_than_equal"
    assert dlq_rows[4].error_details[0].type == "value_error"
    assert dlq_rows[5].error_details[0].loc == ["sale_price_cad"]
    assert all(row.source_id == "producer_stream" for row in dlq_rows)
    assert all(row.data_origin == "synthetic" for row in dlq_rows)


def test_tombstone_becomes_malformed_json_dlq() -> None:
    pass_rows, dlq_rows = split_batch([None], context=_context())

    assert pass_rows == []
    assert len(dlq_rows) == 1
    envelope = dlq_rows[0]
    assert envelope.error_type == "malformed_json"
    assert envelope.raw_payload == "null"
    assert envelope.error_details[0].msg == "Kafka message value is null (tombstone)"
    assert envelope.batch_id == "batch-run"
    assert envelope.ingested_at == FIXED_TIME


def test_dlq_falls_back_to_context_provenance() -> None:
    event = _event(_source_id="   ", _data_origin="legacy")
    _, dlq_rows = split_batch([json.dumps(event)], context=_context())

    assert len(dlq_rows) == 1
    assert dlq_rows[0].source_id == "producer_stream"
    assert dlq_rows[0].data_origin == "synthetic"


def test_process_batch_writes_pass_then_dlq(
    settings: LakehouseSettings,
) -> None:
    events: list[str] = []
    catalog = FakeTransactionCatalog(events=events)
    tables = ensure_transaction_tables(as_catalog(catalog), settings=settings)

    counts = process_batch(_mixed_events(), tables=tables, context=_context(), settings=settings)

    assert counts.received == 8
    assert counts.committed == 2
    assert counts.quarantined == 6
    assert events == ["pass_append", "dlq_append"]
    appended = pass_table(catalog).appended[0]
    assert appended.column("_ingested_at").to_pylist() == [FIXED_TIME, FIXED_TIME]
    assert appended.column("grantees").to_pylist()[0] == []
    assert appended.column("encumbrances").to_pylist()[0] == []
    assert len(dlq_table(catalog).appended[0]) == 6


def test_process_batch_only_writes_dlq_when_no_valid_rows(
    settings: LakehouseSettings,
) -> None:
    events: list[str] = []
    catalog = FakeTransactionCatalog(events=events)
    tables = ensure_transaction_tables(as_catalog(catalog), settings=settings)

    counts = process_batch([None, b"{bad"], tables=tables, context=_context(), settings=settings)

    assert counts.received == 2
    assert counts.committed == 0
    assert counts.quarantined == 2
    assert events == ["dlq_append"]
    assert pass_table(catalog).appended == []


def test_process_batch_sanitizes_secret_and_pii_on_append_failure(
    settings: LakehouseSettings,
) -> None:
    secret = settings.warehouse_rw.secret_access_key.get_secret_value()
    owner_id = "owner-fixture-0001"
    email = "alex@example.invalid"
    catalog = FakeTransactionCatalog()
    tables = ensure_transaction_tables(as_catalog(catalog), settings=settings)
    pass_table(catalog).fail_append = RuntimeError(f"boom {secret} {owner_id} {email}")

    with pytest.raises(TransactionIngestError) as exc_info:
        process_batch(_mixed_events(), tables=tables, context=_context(), settings=settings)

    message = str(exc_info.value)
    assert "***" in message
    assert secret not in message
    assert owner_id not in message
    assert email not in message
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__context__ is None
    assert pass_table(catalog).appended == []
    assert dlq_table(catalog).appended == []


def test_tombstone_and_empty_dlq_do_not_mangle_error_text(
    settings: LakehouseSettings,
) -> None:
    catalog = FakeTransactionCatalog()
    tables = ensure_transaction_tables(as_catalog(catalog), settings=settings)
    dlq_table(catalog).fail_append = RuntimeError("cannot append null value after tombstone")

    with pytest.raises(TransactionIngestError) as exc_info:
        process_batch([None, b""], tables=tables, context=_context(), settings=settings)

    message = str(exc_info.value)
    assert "cannot append null value after tombstone" in message
    assert message.count("***") == 0
