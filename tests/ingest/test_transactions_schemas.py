"""Static schemas, table preparation, and Arrow append contract for the transaction stream."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pyarrow as pa
from tests.ingest.transactions_fakes import (
    FakeTransactionCatalog,
    as_catalog,
    dlq_table,
    pass_table,
)

from canadian_buildings.config.transactions import PropertyTransactionV1
from canadian_buildings.contracts.dlq import PropertyTransactionDlqV1
from canadian_buildings.contracts.gateway import GatewayContext, validate_property_transaction
from canadian_buildings.contracts.pii import pii_table_properties
from canadian_buildings.ingest.transactions.schemas import (
    DLQ_ARROW_SCHEMA,
    DLQ_ICEBERG_SCHEMA,
    DLQ_IDENTIFIER,
    PASS_ARROW_SCHEMA,
    PASS_ICEBERG_SCHEMA,
    PASS_IDENTIFIER,
    ensure_transaction_tables,
)
from canadian_buildings.ingest.transactions.writer import append_dlq_rows, append_pass_rows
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


def test_pass_and_dlq_schemas_cover_the_contract() -> None:
    assert [field.name for field in PASS_ICEBERG_SCHEMA.fields] == [
        "transaction_id",
        "odb_id",
        "owner_id",
        "status",
        "sale_price_cad",
        "grantors",
        "grantees",
        "encumbrances",
        "event_ts",
        "deed_covenants_or_notes",
        "_data_origin",
        "_source_id",
        "_batch_id",
        "_chaos_mode",
        "_ingested_at",
    ]
    assert [field.name for field in DLQ_ICEBERG_SCHEMA.fields] == [
        "raw_payload",
        "error_type",
        "error_details",
        "contract_version",
        "_ingested_at",
        "_batch_id",
        "_data_origin",
        "_source_id",
    ]
    assert PASS_ARROW_SCHEMA.field("event_ts").type == pa.timestamp("us", tz="UTC")
    assert PASS_ARROW_SCHEMA.field("_ingested_at").type == pa.timestamp("us", tz="UTC")
    assert DLQ_ARROW_SCHEMA.field("_ingested_at").type == pa.timestamp("us", tz="UTC")
    for name in ("grantors", "grantees", "encumbrances"):
        assert pa.types.is_large_list(PASS_ARROW_SCHEMA.field(name).type)
        assert pa.types.is_struct(PASS_ARROW_SCHEMA.field(name).type.value_type)
    assert pa.types.is_large_list(DLQ_ARROW_SCHEMA.field("error_details").type)


def test_ensure_creates_tables_with_pii_properties(settings: LakehouseSettings) -> None:
    catalog = FakeTransactionCatalog()

    ensure_transaction_tables(as_catalog(catalog), settings=settings)

    assert set(catalog.tables) == {PASS_IDENTIFIER, DLQ_IDENTIFIER}
    assert pass_table(catalog).properties == pii_table_properties()
    assert not any(key.startswith("pii.") for key in dlq_table(catalog).properties)
    assert [identifier for identifier, _ in catalog.created] == [PASS_IDENTIFIER, DLQ_IDENTIFIER]
    assert pass_table(catalog).property_mutations == []


def test_ensure_is_idempotent_when_converged(settings: LakehouseSettings) -> None:
    catalog = FakeTransactionCatalog()
    ensure_transaction_tables(as_catalog(catalog), settings=settings)

    ensure_transaction_tables(as_catalog(catalog), settings=settings)

    assert len(catalog.created) == 2
    assert catalog.tables[PASS_IDENTIFIER].property_mutations == []
    assert catalog.tables[DLQ_IDENTIFIER].property_mutations == []


def test_ensure_reconciles_drifted_and_stale_pii_properties(
    settings: LakehouseSettings,
) -> None:
    catalog = FakeTransactionCatalog()
    ensure_transaction_tables(as_catalog(catalog), settings=settings)
    table = catalog.tables[PASS_IDENTIFIER]
    table.properties["pii.owner_id"] = "false"
    table.properties.pop("pii.grantees.email")
    table.properties["pii.stale"] = "true"

    ensure_transaction_tables(as_catalog(catalog), settings=settings)

    assert {key: value for key, value in table.properties.items() if key.startswith("pii.")} == (
        pii_table_properties()
    )
    assert table.property_mutations == [
        {
            "set": {"pii.owner_id": "true", "pii.grantees.email": "true"},
            "remove": ["pii.stale"],
        }
    ]


def test_append_pass_rows_adds_microsecond_utc_ingested_at(
    settings: LakehouseSettings,
) -> None:
    catalog = FakeTransactionCatalog()
    tables = ensure_transaction_tables(as_catalog(catalog), settings=settings)
    row = PropertyTransactionV1.model_validate(_event(), by_alias=True, by_name=False)

    count = append_pass_rows(tables.pass_table, [row], ingested_at=FIXED_TIME)

    assert count == 1
    appended = pass_table(catalog).appended[0]
    assert appended.schema.field("_ingested_at").type == pa.timestamp("us", tz="UTC")
    assert appended.column("_ingested_at").to_pylist() == [FIXED_TIME]
    assert appended.column("grantees").to_pylist() == [[]]
    assert appended.column("encumbrances").to_pylist() == [[]]
    assert appended.column("event_ts").to_pylist() == [None]
    assert appended.column("deed_covenants_or_notes").to_pylist() == [None]
    assert appended.column("_source_id").to_pylist() == ["producer_stream"]
    assert appended.column("_batch_id").to_pylist() == ["batch-fixture-0001"]


def test_append_dlq_rows_uses_each_envelopes_ingested_at(
    settings: LakehouseSettings,
) -> None:
    catalog = FakeTransactionCatalog()
    tables = ensure_transaction_tables(as_catalog(catalog), settings=settings)
    envelope = validate_property_transaction(b'{"bad":', context=_context())
    assert isinstance(envelope, PropertyTransactionDlqV1)

    count = append_dlq_rows(tables.dlq_table, [envelope])

    assert count == 1
    appended = dlq_table(catalog).appended[0]
    assert appended.schema.field("_ingested_at").type == pa.timestamp("us", tz="UTC")
    assert appended.column("_ingested_at").to_pylist() == [FIXED_TIME]
    assert appended.column("error_type").to_pylist() == ["malformed_json"]
    assert appended.column("error_details").to_pylist() == [
        [{"loc": [], "msg": "Expecting value", "type": "json_invalid"}]
    ]


def test_append_empty_sequences_does_not_write(settings: LakehouseSettings) -> None:
    catalog = FakeTransactionCatalog()
    tables = ensure_transaction_tables(as_catalog(catalog), settings=settings)

    assert append_pass_rows(tables.pass_table, [], ingested_at=FIXED_TIME) == 0
    assert append_dlq_rows(tables.dlq_table, []) == 0
    assert pass_table(catalog).appended == []
    assert dlq_table(catalog).appended == []


def test_append_dlq_rows_normalizes_non_utc_ingested_at(
    settings: LakehouseSettings,
) -> None:
    catalog = FakeTransactionCatalog()
    tables = ensure_transaction_tables(as_catalog(catalog), settings=settings)
    context = GatewayContext(
        batch_id="batch-run",
        source_id="producer_stream",
        data_origin="synthetic",
        ingested_at=datetime(2026, 1, 15, 7, 0, 0, 123456, tzinfo=timezone(timedelta(hours=-5))),
    )
    envelope = validate_property_transaction(b'{"bad":', context=context)
    assert isinstance(envelope, PropertyTransactionDlqV1)

    append_dlq_rows(tables.dlq_table, [envelope])

    assert dlq_table(catalog).appended[0].column("_ingested_at").to_pylist() == [FIXED_TIME]
