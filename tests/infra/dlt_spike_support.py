"""Shared support for the dlt Track A write-path spike.

The spike writes synthetic portal-shaped rows through a thin ``@dlt.destination``
that appends PyArrow batches to Lakekeeper/Garage through
``get_iceberg_catalog()``. This module is import-safe offline: the catalog is
only constructed inside :func:`build_iceberg_destination`, so the offline naming
tests can import the payload and Arrow helpers without touching the live stack.

dlt 1.33 configures naming on the destination (``naming_convention="direct"``),
not on ``dlt.pipeline``; the destination decorator also defaults to
``skip_dlt_columns_and_tables=True`` and ``max_table_nesting=0``. Those defaults
are pinned explicitly here because they are load-bearing: they keep payload
column names verbatim, suppress dlt's ``_dlt_*`` bookkeeping columns, and stop
nested values from becoming child tables.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Final, cast
from urllib.parse import urlparse

import dlt
import pyarrow as pa
from dlt.common.schema.typing import TTableSchema
from pyiceberg.catalog import Catalog
from pyiceberg.exceptions import NoSuchNamespaceError, NoSuchTableError
from pyiceberg.io.pyarrow import schema_to_pyarrow
from pyiceberg.table import Table

from canadian_buildings.lakehouse.clients import (
    DUCKDB_CATALOG_ALIAS,
    get_duckdb_connection,
    get_iceberg_catalog,
)
from canadian_buildings.lakehouse.redaction import redact_secrets
from canadian_buildings.lakehouse.settings import LakehouseSettings

SPIKE_NAMESPACE_PREFIX: Final = "dlt_spike"
SPIKE_TABLE: Final = "permits_verbatim"
EVOLVED_COLUMN: Final = "PERMIT_STATUS"

# Real portal headers only: UPPER_SNAKE_CASE (Toronto/Kitchener), camelCase
# (ArcGIS exports) and snake_case (StatCan ODA). No spaces or punctuation, so a
# naming-convention regression cannot hide behind an unrealistic header.
SPIKE_COLUMNS: Final[tuple[str, ...]] = (
    "PERMIT_NUM",
    "ApplicationDate",
    "EST_CONST_COST",
    "BUILDER_NAME",
    "street_no",
    "nested",
)
EVOLVED_COLUMNS: Final[tuple[str, ...]] = (*SPIKE_COLUMNS, EVOLVED_COLUMN)

PURGE_TIMEOUT_SECONDS: Final = 10.0
PURGE_POLL_SECONDS: Final = 0.25


def _row(
    permit_num: str,
    application_date: date,
    cost: str,
    builder: str,
    street_no: str,
    nested_key: str,
    status: str | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "PERMIT_NUM": permit_num,
        "ApplicationDate": application_date,
        "EST_CONST_COST": cost,
        "BUILDER_NAME": builder,
        "street_no": street_no,
        # A nested value stays in the parent record; dlt must not unnest it into
        # a `permits_verbatim__nested` child table.
        "nested": {"k": nested_key},
    }
    if status is not None:
        row[EVOLVED_COLUMN] = status
    return row


SPIKE_ROWS: Final[tuple[dict[str, Any], ...]] = (
    _row("26 000001 BLD", date(2026, 1, 15), "50,000", "FAKE BUILDER INC.", "123", "v"),
    _row("26 000002 BLD", date(2026, 2, 1), "0", "SAMPLE BUILDERS LTD.", "456", "w"),
)
EVOLVED_ROWS: Final[tuple[dict[str, Any], ...]] = (
    _row("26 000003 BLD", date(2026, 3, 1), "1", "EXAMPLE BUILDERS", "789", "x", "Issued"),
)


def _to_microsecond_utc(table: pa.Table) -> pa.Table:
    """Narrow every timestamp column to microsecond precision in UTC.

    PyIceberg rejects nanosecond timestamps, and an append whose schema mixes tz
    awareness with the existing table cannot be unioned.
    """
    fields: list[pa.Field] = []
    arrays: list[pa.ChunkedArray] = []
    for field, column in zip(table.schema, table.columns, strict=True):
        if pa.types.is_timestamp(field.type):
            target = pa.timestamp("us", tz="UTC")
            if field.type != target:
                # safe=False truncates sub-microsecond nanoseconds instead of
                # raising ArrowInvalid, matching PyIceberg's microsecond schema.
                column = column.cast(target, safe=False)
            fields.append(pa.field(field.name, target, nullable=field.nullable))
        else:
            fields.append(field)
        arrays.append(column)
    return pa.Table.from_arrays(arrays, schema=pa.schema(fields))


def arrow_from_items(
    items: Sequence[Mapping[str, Any]] | pa.RecordBatch | pa.Table,
) -> pa.Table:
    """Convert one destination batch into an Arrow table with verbatim names.

    dlt hands a ``pyarrow.RecordBatch`` when the destination declares a
    ``loader_file_format`` (the live path) and a list of dicts otherwise, so both
    shapes are accepted. ``ValueError`` is raised on an empty dict batch or on
    items that disagree on column order, because a silent reorder would corrupt a
    verbatim raw table.
    """
    if isinstance(items, pa.RecordBatch):
        table = pa.Table.from_batches([items])
    elif isinstance(items, pa.Table):
        table = items
    else:
        if not items:
            raise ValueError("dlt destination received no items")
        names = list(items[0])
        for item in items[1:]:
            if list(item) != names:
                raise ValueError("dlt destination items disagree on column order")
        table = pa.Table.from_pylist([dict(item) for item in items])
    return _to_microsecond_utc(table)


def align_to_schema(arrow: pa.Table, target: pa.Schema) -> pa.Table:
    """Pad missing columns with typed nulls and order columns like the target.

    Raw portal batches can omit fields an earlier batch already wrote, and an
    Iceberg append requires every table column, so sparse batches are padded
    rather than rejected.
    """
    missing = [name for name in target.names if name not in arrow.column_names]
    for name in missing:
        arrow = arrow.append_column(name, pa.nulls(arrow.num_rows, type=target.field(name).type))
    extra = [name for name in arrow.column_names if name not in target.names]
    if extra:
        raise ValueError(f"batch has columns absent from the Iceberg table: {extra}")
    return arrow.select(target.names)


def _evolve_and_append(catalog: Catalog, identifier: str, arrow: pa.Table) -> None:
    namespace, _, _ = identifier.rpartition(".")
    if not catalog.namespace_exists(namespace):
        catalog.create_namespace(namespace)
    if catalog.table_exists(identifier):
        table = catalog.load_table(identifier)
        existing = set(table.schema().column_names)
        if any(name not in existing for name in arrow.column_names):
            table.update_schema().union_by_name(arrow.schema).commit()
            table.refresh()
    else:
        table = catalog.create_table(identifier, schema=arrow.schema)
    table.append(align_to_schema(arrow, schema_to_pyarrow(table.schema())))


@dataclass(frozen=True)
class IcebergDestination:
    """A dlt destination plus the catalog instance it writes through."""

    destination: Any
    catalog: Catalog
    namespace: str
    table_name: str

    @property
    def identifier(self) -> str:
        return f"{self.namespace}.{self.table_name}"


def _sanitized_error(
    exc: Exception,
    settings: LakehouseSettings,
    context: str,
) -> RuntimeError:
    """Return a credential-free error for dlt's retry loop and CI logs.

    dlt retries a failing destination five times and prints the last failure, so
    a Lakekeeper or S3 error must never carry a scoped key into those logs.
    """
    detail = redact_secrets(str(exc), settings).strip()
    message = f"{context}: {type(exc).__name__}"
    if detail:
        message = f"{message}: {detail}"
    return RuntimeError(message)


def build_iceberg_destination(
    settings: LakehouseSettings,
    namespace: str,
    table_name: str = SPIKE_TABLE,
) -> IcebergDestination:
    """Return a dlt destination that appends Arrow batches to Lakekeeper.

    The target table is derived from ``table["name"]`` rather than hardcoded, so
    an accidental child table would land in the namespace and fail the
    no-child-table assertion instead of being silently dropped.
    """
    try:
        catalog = get_iceberg_catalog(settings)
    except Exception as exc:
        raise _sanitized_error(
            exc,
            settings,
            f"failed to open the Iceberg catalog for {namespace}",
        ) from None

    def _destination(items: list[Any], table: TTableSchema) -> None:
        identifier = f"{namespace}.{table['name']}"
        try:
            _evolve_and_append(catalog, identifier, arrow_from_items(items))
        except Exception as exc:
            raise _sanitized_error(exc, settings, f"failed to append to {identifier}") from None

    # dlt's stub expects the destination callable to carry a ParamSpec for
    # injected config; this destination takes no injected arguments.
    destination: Any = dlt.destination(
        name="lakekeeper_iceberg",
        loader_file_format="parquet",
        batch_size=1000,
        naming_convention="direct",
        skip_dlt_columns_and_tables=True,
        max_table_nesting=0,
    )(cast(Any, _destination))

    return IcebergDestination(
        destination=destination,
        catalog=catalog,
        namespace=namespace,
        table_name=table_name,
    )


def write_rows(
    built: IcebergDestination,
    rows: Sequence[Mapping[str, Any]],
    *,
    pipelines_dir: Path,
    pipeline_name: str,
) -> None:
    """Run one append-only dlt load into the built destination."""
    pipeline = dlt.pipeline(
        pipeline_name=pipeline_name,
        destination=built.destination,
        dataset_name=built.namespace,
        pipelines_dir=str(pipelines_dir),
    )
    pipeline.run(
        dlt.resource(cast(Any, list(rows)), name=built.table_name, write_disposition="append")
    )


def duckdb_rows(
    settings: LakehouseSettings,
    namespace: str,
    table_name: str,
    order_column: str,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Read the Iceberg table back through ``get_duckdb_connection()``.

    ``SELECT *`` makes ``cursor.description`` report the stored column names, and
    the quoted ``ORDER BY`` identifier proves the mixed-case name resolves
    case-sensitively.
    """
    connection = get_duckdb_connection(settings)
    try:
        query = (
            f'SELECT * FROM {DUCKDB_CATALOG_ALIAS}."{namespace}"."{table_name}" '
            f'ORDER BY "{order_column}"'
        )
        cursor = connection.execute(query)
        description = cursor.description or ()
        names = [column[0] for column in description]
        rows = [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]
        return names, rows
    finally:
        connection.close()


def s3_prefix(location: str) -> str:
    """Return the object-key prefix for an Iceberg table location."""
    parsed = urlparse(location)
    if parsed.scheme != "s3":
        raise ValueError(f"unexpected table location scheme: {parsed.scheme}")
    prefix = parsed.path.strip("/")
    if not prefix:
        raise ValueError(f"table location has no key prefix: {location}")
    return f"{prefix}/"


def list_keys(s3: Any, bucket: str, prefix: str) -> list[str]:
    keys: list[str] = []
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for item in page.get("Contents", []):
            key = item.get("Key")
            if isinstance(key, str):
                keys.append(key)
    return keys


def _wait_for_empty_prefix(s3: Any, bucket: str, prefix: str) -> None:
    deadline = time.monotonic() + PURGE_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if not list_keys(s3, bucket, prefix):
            return
        time.sleep(PURGE_POLL_SECONDS)


def _purge_prefix(s3: Any, bucket: str, prefix: str) -> None:
    for key in list_keys(s3, bucket, prefix):
        s3.delete_object(Bucket=bucket, Key=key)


def purge_spike_namespace(
    catalog: Catalog,
    s3: Any,
    bucket: str,
    namespace: str,
    extra_prefixes: Iterable[str] = (),
) -> None:
    """Drop the spike namespace and every object under its table prefixes.

    Mirrors ``tests/infra/live/test_iceberg_roundtrip.py``: purge tables first so
    Lakekeeper forgets them, then delete the S3 payload so a rerun starts clean.
    """
    prefixes = list(extra_prefixes)
    if catalog.namespace_exists(namespace):
        try:
            identifiers = catalog.list_tables(namespace)
        except NoSuchNamespaceError:
            identifiers = []
        for identifier in identifiers:
            try:
                table: Table = catalog.load_table(identifier)
                prefixes.append(s3_prefix(table.location()))
            except NoSuchTableError:
                pass
            with contextlib.suppress(NoSuchTableError):
                catalog.purge_table(identifier)
        with contextlib.suppress(NoSuchNamespaceError):
            catalog.drop_namespace(namespace)

    for prefix in dict.fromkeys(prefixes):
        _wait_for_empty_prefix(s3, bucket, prefix)
        _purge_prefix(s3, bucket, prefix)
