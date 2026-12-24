"""In-process registry of source ingest adapters.

The runtime is not a packaged application (``pyproject.toml`` sets
``package = false``), so ``importlib.metadata`` entry points are unavailable.
Adapters register by importing this module and calling ``register_adapter``.
Duplicate registration fails closed: a double import must not silently replace
a previously registered adapter.
"""

from __future__ import annotations

from .adapters import SourceAdapter
from .errors import IngestConfigError

_ADAPTERS: dict[str, SourceAdapter] = {}


def register_adapter(adapter: SourceAdapter, *, replace: bool = False) -> None:
    """Register ``adapter`` under its ``source_id``.

    Raises ``IngestConfigError`` when the id is already taken and ``replace`` is
    false, so an accidental double registration is a startup failure.
    """
    source_id = adapter.spec().source_id
    if source_id in _ADAPTERS and not replace:
        raise IngestConfigError(f"adapter for {source_id!r} is already registered")
    _ADAPTERS[source_id] = adapter


def registered_adapters() -> dict[str, SourceAdapter]:
    """Return a snapshot copy of the registered adapters."""
    return dict(_ADAPTERS)


def get_adapter(source_id: str) -> SourceAdapter:
    """Return the adapter registered for ``source_id``."""
    try:
        return _ADAPTERS[source_id]
    except KeyError as exc:
        raise IngestConfigError(f"no source ingest adapter registered for {source_id!r}") from exc
