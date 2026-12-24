"""Boundary doubles for the transactions consumer tests.

These are broker, catalog, and Iceberg-table doubles, not internal collaborator
mocks: each records the observable contract (appended Arrow rows, table
properties, Kafka commits) so tests assert external behavior.
"""

from __future__ import annotations

import builtins
from collections.abc import Mapping, Sequence
from typing import Any, cast

import pyarrow as pa
from pyiceberg.catalog import Catalog
from pyiceberg.io.pyarrow import schema_to_pyarrow
from pyiceberg.schema import Schema

from canadian_buildings.ingest.transactions.schemas import (
    DLQ_IDENTIFIER,
    PASS_IDENTIFIER,
)


class FakeKafkaError:
    def __init__(
        self,
        code: int,
        *,
        name: builtins.str = "FAKE_ERROR",
        text: builtins.str = "fake error",
    ) -> None:
        self._code = code
        self._name = name
        self._text = text

    def code(self) -> int:
        return self._code

    def name(self) -> builtins.str:
        return self._name

    def str(self) -> builtins.str:
        return self._text


class FakeMessage:
    def __init__(self, value: bytes | None, *, error: FakeKafkaError | None = None) -> None:
        self._value = value
        self._error = error

    def value(self) -> bytes | None:
        return self._value

    def error(self) -> FakeKafkaError | None:
        return self._error


class FakeConsumer:
    """Scripted broker double that records subscriptions and commits."""

    def __init__(
        self,
        messages: Sequence[FakeMessage | None],
        *,
        events: list[str] | None = None,
    ) -> None:
        self._messages = list(messages)
        self.subscriptions: list[list[str]] = []
        self.commits: list[bool] = []
        self.closed = False
        self.fail_subscribe: Exception | None = None
        self.fail_poll: Exception | None = None
        self.fail_commit: Exception | None = None
        self.events = events if events is not None else []

    def subscribe(self, topics: list[str]) -> None:
        if self.fail_subscribe is not None:
            raise self.fail_subscribe
        self.subscriptions.append(list(topics))

    def poll(self, timeout: float) -> FakeMessage | None:
        if self.fail_poll is not None:
            raise self.fail_poll
        return self._messages.pop(0) if self._messages else None

    def commit(self, **kwargs: Any) -> list[Any]:
        if self.fail_commit is not None:
            raise self.fail_commit
        self.commits.append(bool(kwargs.get("asynchronous")))
        self.events.append("commit")
        return []

    def close(self) -> None:
        self.closed = True


class FakeTransaction:
    """Transaction double that applies staged property updates on commit."""

    def __init__(self, table: FakeTransactionTable) -> None:
        self._table = table
        self._set: dict[str, str] = {}
        self._remove: list[str] = []
        self.committed = False

    def __enter__(self) -> FakeTransaction:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        if exc_type is None:
            self.commit_transaction()

    def set_properties(self, properties: Mapping[str, str]) -> FakeTransaction:
        self._set.update(properties)
        return self

    def remove_properties(self, *keys: str) -> FakeTransaction:
        self._remove.extend(keys)
        return self

    def commit_transaction(self) -> None:
        if self._table.fail_property_commit is not None:
            raise self._table.fail_property_commit
        self._table.properties.update(self._set)
        for key in self._remove:
            self._table.properties.pop(key, None)
        self._table.property_mutations.append(
            {"set": dict(self._set), "remove": list(self._remove)}
        )
        self.committed = True


class FakeTransactionTable:
    """Iceberg table double that enforces the declared schema on append."""

    def __init__(
        self,
        identifier: str,
        schema: Schema,
        properties: Mapping[str, str],
        *,
        events: list[str] | None = None,
    ) -> None:
        self.identifier = identifier
        self._schema = schema
        self._arrow_schema = schema_to_pyarrow(schema)
        self.properties = dict(properties)
        self.appended: list[pa.Table] = []
        self.property_mutations: list[dict[str, Any]] = []
        self.fail_append: Exception | None = None
        self.fail_property_commit: Exception | None = None
        self.events = events if events is not None else []

    def schema(self) -> Schema:
        return self._schema

    def append(self, table: pa.Table) -> None:
        if self.fail_append is not None:
            raise self.fail_append
        assert table.schema.equals(self._arrow_schema, check_metadata=False), (
            f"append schema mismatch for {self.identifier}: {table.schema} != {self._arrow_schema}"
        )
        self.appended.append(table)
        self.events.append("pass_append" if self.identifier == PASS_IDENTIFIER else "dlq_append")

    def transaction(self) -> FakeTransaction:
        return FakeTransaction(self)

    def location(self) -> str:
        return f"s3://warehouse/{self.identifier}"


class FakeTransactionCatalog:
    """Catalog double supporting Iceberg schemas and table properties."""

    def __init__(self, *, events: list[str] | None = None) -> None:
        self.namespaces: set[str] = set()
        self.tables: dict[str, FakeTransactionTable] = {}
        self.created: list[tuple[str, Schema]] = []
        self.closed = False
        self.events = events if events is not None else []

    def create_namespace_if_not_exists(self, namespace: str) -> None:
        self.namespaces.add(namespace)

    def namespace_exists(self, namespace: str) -> bool:
        return namespace in self.namespaces

    def create_table_if_not_exists(
        self,
        identifier: str,
        schema: Schema,
        *,
        properties: Mapping[str, str] | None = None,
    ) -> FakeTransactionTable:
        existing = self.tables.get(identifier)
        if existing is not None:
            return existing
        table = FakeTransactionTable(
            identifier,
            schema,
            properties or {},
            events=self.events,
        )
        self.tables[identifier] = table
        self.created.append((identifier, schema))
        return table

    def load_table(self, identifier: str) -> FakeTransactionTable:
        return self.tables[identifier]

    def table_exists(self, identifier: str) -> bool:
        return identifier in self.tables

    def close(self) -> None:
        self.closed = True


def as_catalog(catalog: FakeTransactionCatalog) -> Catalog:
    """Type-level bridge for the catalog double used by production signatures."""
    return cast(Catalog, catalog)


def dlq_table(catalog: FakeTransactionCatalog) -> FakeTransactionTable:
    return catalog.tables[DLQ_IDENTIFIER]


def pass_table(catalog: FakeTransactionCatalog) -> FakeTransactionTable:
    return catalog.tables[PASS_IDENTIFIER]
