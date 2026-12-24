"""Deterministic Zstd Parquet backfill for synthetic property transactions.

The Arrow schema is inferred per batch and then hardened so nullable or empty
fields still carry a concrete type. A hard-coded schema would make every
``bad-schema`` backfill fail, including the supported single-row case, while
leaving ``pa.null()`` columns would make the Parquet file unusable downstream.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final, cast

import pyarrow as pa
import pyarrow.parquet as pq

from .errors import BackfillError, OutputError

PARQUET_COMPRESSION: Final = "zstd"

BACKFILL_COLUMNS: Final[tuple[str, ...]] = (
    "transaction_id",
    "odb_id",
    "owner_id",
    "status",
    "sale_price_cad",
    "event_ts",
    "grantors",
    "grantees",
    "encumbrances",
    "deed_covenants_or_notes",
    "_data_origin",
    "_source_id",
    "_batch_id",
    "_chaos_mode",
)

GRANTORS_TYPE: Final = pa.list_(
    pa.struct([pa.field("name", pa.string()), pa.field("ownership_pct", pa.float64())])
)
GRANTEES_TYPE: Final = pa.list_(
    pa.struct(
        [
            pa.field("name", pa.string()),
            pa.field("ownership_pct", pa.float64()),
            pa.field("email", pa.string()),
        ]
    )
)
ENCUMBRANCES_TYPE: Final = pa.list_(
    pa.struct(
        [
            pa.field("type", pa.string()),
            pa.field("holder", pa.string()),
            pa.field("amount_cad", pa.int64()),
        ]
    )
)

DEFAULT_TYPES: Final[dict[str, pa.DataType]] = {
    "transaction_id": pa.string(),
    "odb_id": pa.string(),
    "owner_id": pa.string(),
    "status": pa.string(),
    "sale_price_cad": pa.int64(),
    "event_ts": pa.string(),
    "grantors": GRANTORS_TYPE,
    "grantees": GRANTEES_TYPE,
    "encumbrances": ENCUMBRANCES_TYPE,
    "deed_covenants_or_notes": pa.string(),
    "_data_origin": pa.string(),
    "_source_id": pa.string(),
    "_batch_id": pa.string(),
    "_chaos_mode": pa.string(),
}

_ARROW_DATA_ERRORS: Final = (
    pa.ArrowInvalid,
    pa.ArrowTypeError,
    pa.ArrowNotImplementedError,
)


def build_table(records: Sequence[Mapping[str, object]]) -> pa.Table:
    """Return a typed Arrow table for ``records`` or raise ``BackfillError``.

    The batch schema is inferred so a uniform ``bad-schema`` mutation remains
    representable (for example ``--count 1``). Null-typed top-level columns and
    null-typed nested party/encumbrance fields are replaced with canonical types
    because PyIceberg and the transactions consumer reject ``pa.null()``.
    """
    inferred = _infer_table(records)
    schema = _schema_from_inferred(inferred.schema)
    try:
        table = pa.Table.from_pylist([dict(record) for record in records], schema=schema)
    except _ARROW_DATA_ERRORS:
        raise BackfillError(_UNIFORM_TYPE_MESSAGE) from None
    if any(_has_null_type(field.type) for field in table.schema):
        raise BackfillError("backfill schema still contains a null type")
    return table


def write_parquet(records: Sequence[Mapping[str, object]], output: Path) -> int:
    """Write ``records`` to ``output`` atomically and return the row count.

    A temporary file in the destination directory is renamed into place only
    after a successful write, so a failure never leaves a truncated Parquet
    file at the requested path.
    """
    table = build_table(records)
    output = Path(output)
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{output.name}.",
            suffix=".tmp",
            dir=output.parent,
        )
    except OSError as exc:
        raise OutputError(_output_message(exc)) from None

    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        try:
            pq.write_table(table, temporary, compression=PARQUET_COMPRESSION)
        except OSError as exc:
            raise OutputError(_output_message(exc)) from None
        except _ARROW_DATA_ERRORS:
            raise BackfillError(_UNIFORM_TYPE_MESSAGE) from None
        try:
            os.replace(temporary, output)
        except OSError as exc:
            raise OutputError(_output_message(exc)) from None
    finally:
        temporary.unlink(missing_ok=True)
    return table.num_rows


_UNIFORM_TYPE_MESSAGE: Final = (
    "backfill rows do not share a uniform column type; use --count 1 for bad-schema"
)


def _infer_table(records: Sequence[Mapping[str, object]]) -> pa.Table:
    if not records:
        raise BackfillError("backfill requires at least one record")
    try:
        return pa.Table.from_pylist([dict(record) for record in records])
    except _ARROW_DATA_ERRORS:
        raise BackfillError(_UNIFORM_TYPE_MESSAGE) from None


def _schema_from_inferred(inferred: pa.Schema) -> pa.Schema:
    names = set(inferred.names)
    unexpected = sorted(names - set(BACKFILL_COLUMNS))
    if unexpected:
        raise BackfillError(f"backfill records carry unexpected fields: {unexpected}")

    fields: list[pa.Field] = []
    for name in BACKFILL_COLUMNS:
        if name in names:
            data_type = _harden_type(name, inferred.field(name).type)
        elif name == "_chaos_mode":
            data_type = DEFAULT_TYPES[name]
        else:
            raise BackfillError(f"backfill records are missing required field: {name}")
        fields.append(pa.field(name, data_type))
    return pa.schema(fields)


def _harden_type(name: str, inferred: pa.DataType) -> pa.DataType:
    if pa.types.is_null(inferred):
        return DEFAULT_TYPES[name]
    if name == "encumbrances" and pa.types.is_list(inferred):
        return ENCUMBRANCES_TYPE
    if name in {"grantors", "grantees"} and pa.types.is_list(inferred):
        return DEFAULT_TYPES[name]
    return inferred


def _has_null_type(data_type: pa.DataType) -> bool:
    if pa.types.is_null(data_type):
        return True
    if pa.types.is_list(data_type):
        return _has_null_type(cast(pa.ListType, data_type).value_type)
    if pa.types.is_struct(data_type):
        return any(_has_null_type(field.type) for field in cast(pa.StructType, data_type))
    return False


def _output_message(exc: OSError) -> str:
    return f"cannot write backfill output: {exc.strerror or type(exc).__name__}"
