"""Deterministic doubles for the source ingest runtime's external boundaries.

These are S3, Iceberg-catalog, and adapter doubles, not internal collaborator
mocks: each one records the calls the runtime makes at a real external
interface (``put_object``, ``create_table``, ``append``) so tests assert the
observable contract rather than implementation details.
"""

from __future__ import annotations

import io
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import pyarrow as pa
from pyiceberg.schema import Schema
from pyiceberg.types import (
    BinaryType,
    BooleanType,
    DateType,
    DoubleType,
    IntegerType,
    LongType,
    NestedField,
    StringType,
    TimestampType,
    TimestamptzType,
)

from canadian_buildings.ingest.adapters import AdapterBatch, AdapterContext, SourceSpec


class FakeS3Error(Exception):
    """A botocore-shaped error so the runtime's missing-key detection applies."""

    def __init__(self, code: str) -> None:
        super().__init__(f"fake s3 error {code}")
        self.response = {"Error": {"Code": code, "Message": f"fake {code}"}}


class _Body:
    def __init__(self, data: bytes) -> None:
        self._buffer = io.BytesIO(data)
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        return self._buffer.read(size)

    def close(self) -> None:
        self.closed = True


class FailingBody:
    """An S3 body that yields one chunk and then fails mid-stream."""

    def __init__(self, error: Exception, prefix: bytes = b"partial-bytes") -> None:
        self._error = error
        self._prefix = prefix
        self._reads = 0
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        self._reads += 1
        if self._reads == 1:
            return self._prefix
        raise self._error

    def close(self) -> None:
        self.closed = True


class FakeS3:
    """In-memory S3 with the four operations the landing cache uses."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.bodies: dict[tuple[str, str], Any] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.failures: dict[str, Exception] = {}
        self.closed = False
        self._etag = 0

    def put_object(
        self,
        *,
        Bucket: str,
        Key: str,
        Body: Any,
        ContentType: str | None = None,
        ContentLength: int | None = None,
    ) -> dict[str, str]:
        self._record(
            "put_object",
            Bucket=Bucket,
            Key=Key,
            ContentType=ContentType,
            ContentLength=ContentLength,
        )
        data = Body.read() if hasattr(Body, "read") else bytes(Body)
        self.objects[(Bucket, Key)] = data
        self._etag += 1
        return {"ETag": f'"s3-etag-{self._etag}"'}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self._record("get_object", Bucket=Bucket, Key=Key)
        try:
            data = self.objects[(Bucket, Key)]
        except KeyError:
            raise FakeS3Error("NoSuchKey") from None
        body = self.bodies.get((Bucket, Key), _Body(data))
        return {"Body": body, "ETag": '"s3-etag"', "ContentLength": len(data)}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, str]:
        self._record("head_object", Bucket=Bucket, Key=Key)
        if (Bucket, Key) not in self.objects:
            raise FakeS3Error("404")
        return {"ETag": '"s3-etag"'}

    def close(self) -> None:
        self.closed = True

    def operations(self, name: str) -> list[dict[str, Any]]:
        return [kwargs for op, kwargs in self.calls if op == name]

    def _record(self, operation: str, **kwargs: Any) -> None:
        self.calls.append((operation, kwargs))
        failure = self.failures.get(operation)
        if failure is not None:
            raise failure


_ARROW_TO_ICEBERG: tuple[tuple[Callable[[pa.DataType], bool], Callable[[], Any]], ...] = (
    (pa.types.is_string, StringType),
    (pa.types.is_large_string, StringType),
    (pa.types.is_boolean, BooleanType),
    (pa.types.is_int32, IntegerType),
    (pa.types.is_int64, LongType),
    (pa.types.is_float64, DoubleType),
    (pa.types.is_date, DateType),
    (pa.types.is_binary, BinaryType),
)


def _iceberg_type(arrow_type: pa.DataType) -> Any:
    if pa.types.is_timestamp(arrow_type):
        return TimestamptzType() if arrow_type.tz is not None else TimestampType()
    if pa.types.is_null(arrow_type):
        raise AssertionError(
            "unexpected pa.null() column; the runtime must declare an explicit dlt column hint"
        )
    for predicate, factory in _ARROW_TO_ICEBERG:
        if predicate(arrow_type):
            return factory()
    raise AssertionError(f"unmapped arrow type: {arrow_type}")


def iceberg_schema(arrow_schema: pa.Schema) -> Schema:
    """Convert an Arrow schema into a unique-id Iceberg schema for the double."""
    return Schema(
        *[
            NestedField(
                index + 1,
                field_.name,
                _iceberg_type(field_.type),
                required=not field_.nullable,
            )
            for index, field_ in enumerate(arrow_schema)
        ]
    )


def merge_schemas(existing: pa.Schema, incoming: pa.Schema) -> pa.Schema:
    """Append columns that ``incoming`` adds, preserving ``existing`` order."""
    names = set(existing.names)
    fields = list(existing)
    fields.extend(field_ for field_ in incoming if field_.name not in names)
    return pa.schema(fields)


class _UpdateBuilder:
    def __init__(self, table: FakeTable) -> None:
        self._table = table
        self._schema: pa.Schema | None = None

    def union_by_name(self, schema: pa.Schema) -> _UpdateBuilder:
        self._schema = schema
        return self

    def commit(self) -> None:
        if self._schema is None:
            raise AssertionError("union_by_name must be called before commit")
        self._table.schema_updates.append(self._schema)
        merged = merge_schemas(self._table.arrow_schema, self._schema)
        self._table.arrow_schema = merged
        self._table.iceberg_schema = iceberg_schema(merged)


class FakeTable:
    """Records every Arrow batch appended through the Iceberg table API."""

    def __init__(self, identifier: str, arrow_schema: pa.Schema) -> None:
        self.identifier = identifier
        self.arrow_schema = arrow_schema
        self.iceberg_schema = iceberg_schema(arrow_schema)
        self.appended: list[pa.Table] = []
        self.schema_updates: list[pa.Schema] = []
        self.fail_append: Exception | None = None

    def schema(self) -> Schema:
        return self.iceberg_schema

    def append(self, table: pa.Table) -> None:
        if self.fail_append is not None:
            raise self.fail_append
        self.appended.append(table)

    def update_schema(self) -> _UpdateBuilder:
        return _UpdateBuilder(self)

    def refresh(self) -> None:
        return None

    def location(self) -> str:
        return f"s3://warehouse/{self.identifier}"


class FakeCatalog:
    """Minimal Iceberg REST catalog double."""

    def __init__(self) -> None:
        self.namespaces: set[str] = set()
        self.tables: dict[str, FakeTable] = {}
        self.created: list[tuple[str, pa.Schema]] = []
        self.closed = False

    def namespace_exists(self, namespace: str) -> bool:
        return namespace in self.namespaces

    def create_namespace(self, namespace: str) -> None:
        self.namespaces.add(namespace)

    def table_exists(self, identifier: str) -> bool:
        return identifier in self.tables

    def create_table(self, identifier: str, schema: pa.Schema) -> FakeTable:
        self.created.append((identifier, schema))
        table = FakeTable(identifier, schema)
        self.tables[identifier] = table
        return table

    def load_table(self, identifier: str) -> FakeTable:
        return self.tables[identifier]

    def list_tables(self, namespace: str) -> list[tuple[str, str]]:
        prefix = f"{namespace}."
        return [
            (namespace, identifier[len(prefix) :])
            for identifier in sorted(self.tables)
            if identifier.startswith(prefix)
        ]

    def close(self) -> None:
        self.closed = True


@dataclass
class StubAdapter:
    """A synthetic source ingest adapter used only by tests."""

    source: SourceSpec
    batch_factory: Callable[[AdapterContext], Iterable[AdapterBatch]]
    seen: list[AdapterContext] = field(default_factory=list)

    def spec(self) -> SourceSpec:
        return self.source

    def batches(self, context: AdapterContext) -> Iterable[AdapterBatch]:
        self.seen.append(context)
        return self.batch_factory(context)


def rows_adapter(
    source_id: str,
    rows: list[Mapping[str, Any]],
    *,
    table_name: str = "permits_raw",
    city: str | None = "toronto",
    source_url: str = "https://example.invalid/permits.csv",
) -> StubAdapter:
    """Build a single-feed adapter that yields ``rows`` once."""
    spec = SourceSpec(
        source_id=source_id,
        source_url=source_url,
        table_name=table_name,
        city=city,
    )
    return StubAdapter(
        source=spec,
        batch_factory=lambda context: [AdapterBatch(source_url=source_url, rows=list(rows))],
    )


def failing_adapter(
    source_id: str,
    error: Exception,
    *,
    table_name: str = "broken_raw",
) -> StubAdapter:
    """Build an adapter whose ``batches`` call raises ``error``."""
    spec = SourceSpec(
        source_id=source_id,
        source_url="https://example.invalid/broken",
        table_name=table_name,
    )

    def _raise(context: AdapterContext) -> Iterable[AdapterBatch]:
        raise error

    return StubAdapter(source=spec, batch_factory=_raise)
