"""In-process registry of source ingest adapters.

The runtime is not a packaged application (``pyproject.toml`` sets
``package = false``), so ``importlib.metadata`` entry points are unavailable.
Built-in adapters are constructed declaratively by
``canadian_buildings.ingest.builtin.build_builtin_adapters`` and reconciled by
``sync_registry``; ``register_adapter`` remains the low-level hook for explicit
or custom registration. Duplicate registration fails closed: a double import
must not silently replace a previously registered adapter.
"""

from __future__ import annotations

from collections.abc import Mapping

from .adapters import SourceAdapter
from .errors import IngestConfigError

_ADAPTERS: dict[str, SourceAdapter] = {}


def _source_id(adapter: SourceAdapter) -> str:
    """Return a non-blank ``source_id`` or fail closed."""
    source_id = adapter.spec().source_id
    if not source_id.strip():
        raise IngestConfigError("adapter source_id must not be empty")
    return source_id


def _registration_identity(adapter: SourceAdapter) -> object:
    """Return the source config that must not change for a live ``source_id``.

    Built-in adapters expose this explicitly so the registry can distinguish a
    real conflict from a derived-filter refresh without knowing adapter
    internals. Anything else is identified by object identity, which makes a
    foreign adapter under the same id fail closed instead of being clobbered.
    """
    key = getattr(adapter, "registration_identity", None)
    return key() if callable(key) else (type(adapter), id(adapter))


def _registration_key(adapter: SourceAdapter) -> object:
    """Return the full registration key, including derived configuration."""
    key = getattr(adapter, "registration_key", None)
    return key() if callable(key) else _registration_identity(adapter)


def register_adapter(adapter: SourceAdapter, *, replace: bool = False) -> None:
    """Register ``adapter`` under its ``source_id``.

    Raises ``IngestConfigError`` when the id is already taken and ``replace`` is
    false, so an accidental double registration is a startup failure. For the
    config-derived built-in set, use ``sync_registry`` instead.
    """
    source_id = _source_id(adapter)
    if source_id in _ADAPTERS and not replace:
        raise IngestConfigError(f"adapter for {source_id!r} is already registered")
    _ADAPTERS[source_id] = adapter


def sync_registry(desired: Mapping[str, SourceAdapter]) -> None:
    """Make the process registry match ``desired`` atomically.

    Missing ids are added, ids absent from ``desired`` are removed, unchanged
    adapters are retained, and an adapter whose derived configuration changed
    (for example the federal ``csduids`` filter after a city is disabled) is
    replaced. A same-id adapter with a different source configuration raises
    ``IngestConfigError`` before the live mapping is touched, so a conflict
    leaves the registry exactly as it was.
    """
    global _ADAPTERS
    next_adapters: dict[str, SourceAdapter] = {}
    for source_id, adapter in desired.items():
        actual_id = _source_id(adapter)
        if actual_id != source_id:
            raise IngestConfigError(
                f"desired adapter key {source_id!r} does not match its source_id {actual_id!r}"
            )

        current = _ADAPTERS.get(source_id)
        if current is None:
            next_adapters[source_id] = adapter
            continue
        if _registration_identity(current) != _registration_identity(adapter):
            raise IngestConfigError(
                f"adapter for {source_id!r} is already registered with different configuration"
            )
        if _registration_key(current) == _registration_key(adapter):
            next_adapters[source_id] = current
        else:
            next_adapters[source_id] = adapter

    # All desired entries validated above; a conflict cannot leave a partial
    # mapping. Rebinding is a single reference assignment for concurrent readers.
    _ADAPTERS = next_adapters


def registered_adapters() -> dict[str, SourceAdapter]:
    """Return a snapshot copy of the registered adapters."""
    return dict(_ADAPTERS)


def get_adapter(source_id: str) -> SourceAdapter:
    """Return the adapter registered for ``source_id``."""
    try:
        return _ADAPTERS[source_id]
    except KeyError as exc:
        raise IngestConfigError(f"no source ingest adapter registered for {source_id!r}") from exc
