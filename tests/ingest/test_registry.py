"""Adapter registry fail-closed behaviour."""

from __future__ import annotations

import pytest
from tests.ingest.fakes import StubAdapter, rows_adapter

import canadian_buildings.ingest.registry as registry
from canadian_buildings.ingest.adapters import AdapterBatch
from canadian_buildings.ingest.errors import IngestConfigError
from canadian_buildings.ingest.registry import (
    get_adapter,
    register_adapter,
    registered_adapters,
)


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give every test a private registry so global state never leaks."""
    monkeypatch.setattr(registry, "_ADAPTERS", {})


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
    with pytest.raises(IngestConfigError, match="no Track A adapter registered"):
        get_adapter("registry_never_registered")


def test_stub_adapter_is_a_track_a_adapter() -> None:
    adapter = StubAdapter(
        source=rows_adapter("registry_protocol_source", [{"a": "b"}]).source,
        batch_factory=lambda context: [AdapterBatch(source_url="https://x.invalid", rows=[])],
    )

    assert adapter.spec().source_id == "registry_protocol_source"
