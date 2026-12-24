"""Static Iceberg schemas and idempotent table preparation for the transaction stream.

The Iceberg schemas are the source of truth: Arrow schemas are derived once via
``schema_to_pyarrow`` so ``event_ts`` and ``_ingested_at`` are always
microsecond UTC timestamps and nested arrays are typed ``large_list<struct>``
rather than inferred from the first batch.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from pyiceberg.catalog import Catalog
from pyiceberg.io.pyarrow import schema_to_pyarrow
from pyiceberg.schema import Schema
from pyiceberg.table import Table
from pyiceberg.types import (
    DoubleType,
    ListType,
    LongType,
    NestedField,
    StringType,
    StructType,
    TimestamptzType,
)

from canadian_buildings.contracts.pii import PII_PROPERTY_PREFIX, pii_table_properties
from canadian_buildings.lakehouse.settings import LakehouseSettings

from .errors import TransactionIngestError, sanitized_error

NAMESPACE: Final = "ingest_transactions"
PASS_TABLE_NAME: Final = "property_transactions"
DLQ_TABLE_NAME: Final = "dlq_property_transactions"
PASS_IDENTIFIER: Final = f"{NAMESPACE}.{PASS_TABLE_NAME}"
DLQ_IDENTIFIER: Final = f"{NAMESPACE}.{DLQ_TABLE_NAME}"

_PARTY = StructType(
    NestedField(20, "name", StringType(), required=True),
    NestedField(21, "ownership_pct", DoubleType(), required=True),
)
_GRANTEE = StructType(
    NestedField(30, "name", StringType(), required=True),
    NestedField(31, "ownership_pct", DoubleType(), required=True),
    NestedField(32, "email", StringType(), required=True),
)
_ENCUMBRANCE = StructType(
    NestedField(40, "type", StringType(), required=True),
    NestedField(41, "holder", StringType(), required=True),
    NestedField(42, "amount_cad", LongType(), required=False),
)

PASS_ICEBERG_SCHEMA: Final = Schema(
    NestedField(1, "transaction_id", StringType(), required=True),
    NestedField(2, "odb_id", StringType(), required=True),
    NestedField(3, "owner_id", StringType(), required=True),
    NestedField(4, "status", StringType(), required=True),
    NestedField(5, "sale_price_cad", LongType(), required=True),
    NestedField(6, "grantors", ListType(10, _PARTY, element_required=True), required=True),
    NestedField(7, "grantees", ListType(11, _GRANTEE, element_required=True), required=True),
    NestedField(
        8, "encumbrances", ListType(12, _ENCUMBRANCE, element_required=True), required=True
    ),
    NestedField(9, "event_ts", TimestamptzType(), required=False),
    NestedField(13, "deed_covenants_or_notes", StringType(), required=False),
    NestedField(14, "_data_origin", StringType(), required=True),
    NestedField(15, "_source_id", StringType(), required=True),
    NestedField(16, "_batch_id", StringType(), required=True),
    NestedField(17, "_chaos_mode", StringType(), required=False),
    NestedField(18, "_ingested_at", TimestamptzType(), required=True),
)

_ERROR_DETAIL = StructType(
    NestedField(20, "loc", ListType(30, StringType(), element_required=True), required=True),
    NestedField(21, "msg", StringType(), required=True),
    NestedField(22, "type", StringType(), required=True),
)

DLQ_ICEBERG_SCHEMA: Final = Schema(
    NestedField(1, "raw_payload", StringType(), required=True),
    NestedField(2, "error_type", StringType(), required=True),
    NestedField(
        3, "error_details", ListType(10, _ERROR_DETAIL, element_required=True), required=True
    ),
    NestedField(4, "contract_version", StringType(), required=True),
    NestedField(5, "_ingested_at", TimestamptzType(), required=True),
    NestedField(6, "_batch_id", StringType(), required=True),
    NestedField(7, "_data_origin", StringType(), required=True),
    NestedField(8, "_source_id", StringType(), required=True),
)

PASS_ARROW_SCHEMA: Final = schema_to_pyarrow(PASS_ICEBERG_SCHEMA)
DLQ_ARROW_SCHEMA: Final = schema_to_pyarrow(DLQ_ICEBERG_SCHEMA)


@dataclass(frozen=True)
class TransactionTables:
    """The pass and DLQ tables prepared for one run."""

    pass_table: Table
    dlq_table: Table


def ensure_transaction_tables(
    catalog: Catalog,
    *,
    settings: LakehouseSettings,
) -> TransactionTables:
    """Create the namespace/tables if absent and reconcile pass-table PII tags.

    Failures are sanitized and raised outside the ``except`` block so the
    original catalog exception (and any credentials in its traceback locals) is
    not retained as ``__context__``. The DLQ table deliberately has no
    ``pii.*`` properties; only the pass table carries the contract-derived tags.
    """
    tables: TransactionTables | None = None
    failure: TransactionIngestError | None = None
    try:
        catalog.create_namespace_if_not_exists(NAMESPACE)
        pass_table = catalog.create_table_if_not_exists(
            PASS_IDENTIFIER,
            schema=PASS_ICEBERG_SCHEMA,
            properties=pii_table_properties(),
        )
        reconcile_pii_properties(pass_table)
        dlq_table = catalog.create_table_if_not_exists(
            DLQ_IDENTIFIER,
            schema=DLQ_ICEBERG_SCHEMA,
            properties={},
        )
        tables = TransactionTables(pass_table=pass_table, dlq_table=dlq_table)
    except Exception as exc:
        failure = sanitized_error("failed to prepare ingest_transactions tables", exc, settings)
        del exc
    if failure is not None:
        raise failure from None
    if tables is None:
        raise TransactionIngestError("failed to prepare ingest_transactions tables")
    return tables


def reconcile_pii_properties(
    table: Table,
    desired: Mapping[str, str] | None = None,
) -> bool:
    """Converge ``pii.*`` properties and return whether anything changed.

    Missing or wrong values are set; stale ``pii.*`` keys that the contract no
    longer tags are removed. A converged table returns ``False`` without
    opening a transaction, so repeat runs are zero-mutation no-ops.
    """
    expected = dict(pii_table_properties() if desired is None else desired)
    current = table.properties
    to_set = {key: value for key, value in expected.items() if current.get(key) != value}
    stale = tuple(
        sorted(
            key for key in current if key.startswith(PII_PROPERTY_PREFIX) and key not in expected
        )
    )
    if not to_set and not stale:
        return False
    transaction = table.transaction()
    if to_set:
        transaction.set_properties(to_set)
    if stale:
        transaction.remove_properties(*stale)
    # PyIceberg's commit updates the owning Table's metadata in place, so a
    # subsequent append in the same run sees the reconciled properties without
    # an extra refresh().
    transaction.commit_transaction()
    return True
