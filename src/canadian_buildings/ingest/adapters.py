"""Pluggable source ingest adapter interface.

Municipal and StatCan adapters implement ``SourceAdapter`` and are constructed
by ``build_builtin_adapters`` and reconciled by ``sync_registry``; the shared
runtime owns transport policy, landing caching, the provenance envelope, and the
Iceberg write path.

Adapters yield one ``AdapterBatch`` per upstream feed so a source that unions
several feeds (Toronto Active + Cleared, ODB shards) can tag each row with its
own ``_source_url`` while sharing ``_source_id``, ``_batch_id``, and
``_ingested_at``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from .envelope import SourceDataOrigin
from .http import HttpClient
from .landing import LandingCache


@dataclass(frozen=True)
class SourceSpec:
    """Stable identity and target table for one configured source."""

    source_id: str
    source_url: str
    table_name: str
    city: str | None = None
    # Live sources that never cache an upstream archive set this false so the
    # runner does not request a ``landing_rw`` client they will not use.
    uses_landing: bool = True


@dataclass(frozen=True)
class AdapterBatch:
    """One upstream feed's rows plus the URL those rows came from."""

    source_url: str
    rows: Iterable[Mapping[str, Any]]


@dataclass(frozen=True)
class AdapterContext:
    """Run-scoped dependencies handed to an adapter.

    ``http`` and ``landing`` are ``None`` in fixture mode. ``landing`` is also
    ``None`` in live mode for a source whose ``SourceSpec.uses_landing`` is
    false. That makes an accidental live request a type error rather than a
    network call that only a test guard would catch.
    """

    spec: SourceSpec
    offline: bool
    data_origin: SourceDataOrigin
    batch_id: str
    ingested_at: datetime
    http: HttpClient | None
    landing: LandingCache | None
    fixtures_root: Path


class SourceAdapter(Protocol):
    """Protocol implemented by every source ingest adapter."""

    def spec(self) -> SourceSpec:
        """Return the source identity and target raw table."""
        ...

    def batches(self, context: AdapterContext) -> Iterable[AdapterBatch]:
        """Yield raw, unrenamed rows grouped by upstream feed."""
        ...
