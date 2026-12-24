"""Source ingest row provenance envelope.

Every raw row carries the same six ``_``-prefixed fields. They are injected
before ``dlt`` sees the row, because the destination receives an already
normalized Arrow batch and can no longer add columns. Upstream columns are
never renamed: ODB's own ``source_id`` stays ``source_id`` and is distinct from
the envelope's ``_source_id``.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, Literal, get_args

from canadian_buildings.config import DataOrigin

from .errors import EnvelopeCollisionError, IngestConfigError

type SourceDataOrigin = Literal["real", "synthetic"]

ENVELOPE_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "_ingested_at",
        "_source_url",
        "_source_id",
        "_batch_id",
        "_city",
        "_data_origin",
    }
)

# Explicit dlt column hints. Without them dlt infers ``_city`` as ``pa.null()``
# for federal runs where every row is ``None``, and PyIceberg rejects that type.
# ``_ingested_at`` is hinted as a timestamp so the destination always receives a
# microsecond UTC column even when a portal supplies no timestamps at all.
ENVELOPE_COLUMNS: Final[dict[str, dict[str, Any]]] = {
    "_ingested_at": {"data_type": "timestamp", "nullable": False},
    "_source_url": {"data_type": "text", "nullable": False},
    "_source_id": {"data_type": "text", "nullable": False},
    "_batch_id": {"data_type": "text", "nullable": False},
    "_city": {"data_type": "text", "nullable": True},
    "_data_origin": {"data_type": "text", "nullable": False},
}

_SOURCE_ORIGINS: Final[frozenset[str]] = frozenset(get_args(SourceDataOrigin.__value__))
_CONFIGURED_ORIGINS: Final[frozenset[str]] = frozenset(get_args(DataOrigin))


@dataclass(frozen=True)
class EnvelopeContext:
    """Run-scoped provenance shared by every row of one source batch."""

    ingested_at: datetime
    source_url: str
    source_id: str
    batch_id: str
    city: str | None
    data_origin: SourceDataOrigin

    def __post_init__(self) -> None:
        if self.ingested_at.tzinfo is None or self.ingested_at.utcoffset() is None:
            raise IngestConfigError("_ingested_at must be timezone-aware")
        for field_name, value in (
            ("_source_url", self.source_url),
            ("_source_id", self.source_id),
            ("_batch_id", self.batch_id),
        ):
            if not value.strip():
                raise IngestConfigError(f"{field_name} must not be empty")
        origin = str(self.data_origin)
        if origin not in _SOURCE_ORIGINS or origin not in _CONFIGURED_ORIGINS:
            raise IngestConfigError(
                f"_data_origin must be one of {sorted(_SOURCE_ORIGINS)}; got {origin!r}"
            )


def apply_envelope(
    rows: Iterable[Mapping[str, Any]],
    context: EnvelopeContext,
) -> Iterator[dict[str, Any]]:
    """Return each upstream row plus the source ingest envelope.

    A reserved-column collision raises on the offending row rather than
    overwriting upstream data. Every row is checked, not only the first: a
    portal that switches headers mid-feed must fail loudly instead of silently
    dropping a column.
    """
    ingested_at = context.ingested_at.astimezone(UTC)
    for row in rows:
        collisions = ENVELOPE_FIELDS.intersection(row)
        if collisions:
            raise EnvelopeCollisionError(
                f"upstream row already carries reserved envelope columns: {sorted(collisions)}"
            )
        enriched = dict(row)
        enriched.update(
            {
                "_ingested_at": ingested_at,
                "_source_url": context.source_url,
                "_source_id": context.source_id,
                "_batch_id": context.batch_id,
                "_city": context.city,
                "_data_origin": context.data_origin,
            }
        )
        yield enriched
