"""Adapter registry fail-closed behaviour."""

from __future__ import annotations

from collections.abc import Iterable

import pytest
from tests.ingest.fakes import StubAdapter, rows_adapter

from canadian_buildings.ingest.adapters import AdapterBatch, AdapterContext, SourceSpec
from canadian_buildings.ingest.errors import IngestConfigError
from canadian_buildings.ingest.registry import (
    get_adapter,
    register_adapter,
    registered_adapters,
    sync_registry,
)


class KeyedAdapter:
    """A source adapter with an explicit registration identity for sync tests."""

    def __init__(self, source_id: str, identity: str, derived: str) -> None:
        self._spec = SourceSpec(
            source_id=source_id,
            source_url="https://example.invalid/feed",
            table_name="keyed_raw",
        )
        self._identity = identity
        self._derived = derived

    def spec(self) -> SourceSpec:
        return self._spec

    def batches(self, context: AdapterContext) -> Iterable[AdapterBatch]:
        return []

    def registration_identity(self) -> object:
        return (type(self), self._identity)

    def registration_key(self) -> object:
        return (self.registration_identity(), self._derived)


def test_registered_adapters_is_a_snapshot_copy() -> None:
    adapter = rows_adapter("registry_snapshot_source", [{"a": "b"}])
    register_adapter(adapter)

    snapshot = registered_adapters()
    snapshot.clear()

    assert "registry_snapshot_source" in registered_adapters()
    assert get_adapter("registry_snapshot_source") is adapter


def test_duplicate_registration_fails_closed() -> None:
    register_adapter(rows_adapter("registry_duplicate_source", [{"a": "b"}]))

    with pytest.raises(IngestConfigError, match="already registered"):
        register_adapter(rows_adapter("registry_duplicate_source", [{"a": "c"}]))


def test_replace_registration_is_explicit() -> None:
    first = rows_adapter("registry_replace_source", [{"a": "b"}])
    second = rows_adapter("registry_replace_source", [{"a": "c"}])
    register_adapter(first)
    register_adapter(second, replace=True)

    assert get_adapter("registry_replace_source") is second


def test_missing_adapter_raises() -> None:
    with pytest.raises(IngestConfigError, match="no source ingest adapter registered"):
        get_adapter("registry_never_registered")


def test_stub_adapter_is_a_source_adapter() -> None:
    adapter = StubAdapter(
        source=rows_adapter("registry_protocol_source", [{"a": "b"}]).source,
        batch_factory=lambda context: [AdapterBatch(source_url="https://x.invalid", rows=[])],
    )

    assert adapter.spec().source_id == "registry_protocol_source"


def test_sync_registry_adds_missing_and_removes_absent() -> None:
    first = KeyedAdapter("registry_sync_a", "a", "1")
    second = KeyedAdapter("registry_sync_b", "b", "1")

    sync_registry({first.spec().source_id: first})
    assert get_adapter(first.spec().source_id) is first

    sync_registry({second.spec().source_id: second})

    assert registered_adapters() == {second.spec().source_id: second}


def test_sync_registry_preserves_unchanged_adapter() -> None:
    first = KeyedAdapter("registry_sync_unchanged", "same", "1")
    sync_registry({first.spec().source_id: first})

    equivalent = KeyedAdapter("registry_sync_unchanged", "same", "1")
    sync_registry({equivalent.spec().source_id: equivalent})

    assert get_adapter("registry_sync_unchanged") is first


def test_sync_registry_refreshes_derived_config() -> None:
    first = KeyedAdapter("registry_sync_refresh", "same", "1")
    sync_registry({first.spec().source_id: first})

    refreshed = KeyedAdapter("registry_sync_refresh", "same", "2")
    sync_registry({refreshed.spec().source_id: refreshed})

    assert get_adapter("registry_sync_refresh") is refreshed


def test_sync_registry_conflict_leaves_registry_untouched() -> None:
    removed = KeyedAdapter("registry_sync_removed", "removed", "1")
    refresh = KeyedAdapter("registry_sync_refresh_conflict", "refresh", "1")
    conflict = KeyedAdapter("registry_sync_conflict", "old", "1")
    sync_registry(
        {
            removed.spec().source_id: removed,
            refresh.spec().source_id: refresh,
            conflict.spec().source_id: conflict,
        }
    )
    before = registered_adapters()

    missing = KeyedAdapter("registry_sync_missing", "missing", "1")
    refreshed = KeyedAdapter("registry_sync_refresh_conflict", "refresh", "2")
    conflicting = KeyedAdapter("registry_sync_conflict", "new", "1")
    with pytest.raises(IngestConfigError, match="different configuration"):
        sync_registry(
            {
                missing.spec().source_id: missing,
                refreshed.spec().source_id: refreshed,
                conflicting.spec().source_id: conflicting,
            }
        )

    after = registered_adapters()
    assert after == before
    assert all(after[source_id] is before[source_id] for source_id in before)


def test_sync_registry_rejects_mismatched_key() -> None:
    adapter = KeyedAdapter("registry_sync_mismatch", "mismatch", "1")

    with pytest.raises(IngestConfigError, match="does not match its source_id"):
        sync_registry({"wrong_key": adapter})

    assert registered_adapters() == {}


def test_sync_registry_rejects_blank_source_id() -> None:
    adapter = KeyedAdapter("", "blank", "1")

    with pytest.raises(IngestConfigError, match="must not be empty"):
        sync_registry({adapter.spec().source_id: adapter})

    assert registered_adapters() == {}


def test_register_adapter_rejects_blank_source_id() -> None:
    adapter = KeyedAdapter("", "blank", "1")

    with pytest.raises(IngestConfigError, match="must not be empty"):
        register_adapter(adapter)

    assert registered_adapters() == {}


def test_sync_registry_removes_unrelated_registered_adapter() -> None:
    desired = KeyedAdapter("registry_sync_desired", "desired", "1")
    extra = rows_adapter("registry_sync_extra", [{"a": "b"}])
    register_adapter(extra)

    sync_registry({desired.spec().source_id: desired})

    assert registered_adapters() == {desired.spec().source_id: desired}
