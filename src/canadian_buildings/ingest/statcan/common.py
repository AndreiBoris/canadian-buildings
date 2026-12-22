"""Shared StatCan identity, csduid filtering, and archive-member selection."""

from __future__ import annotations

import zipfile
from pathlib import PurePosixPath
from typing import IO, Final

from canadian_buildings.config.models import FederalSource, IngestionConfig
from canadian_buildings.ingest.errors import IngestConfigError, SourceFormatError

# The raw table is part of the Phase 2 contract (docs/roadmap.md §6); a new
# federal source needs an explicit mapping rather than a guessed name.
TABLES: Final[dict[str, str]] = {
    "statcan_oda_v1_on": "statcan_oda_raw",
    "statcan_odb_v3_on": "statcan_odb_raw",
}

# GeoPackage's row-id alias is not a StatCan attribute (docs/data-sources/
# statcan.md calls ``fid`` ignored). Both live and fixture rows drop it so the
# raw column set is identical across modes.
GPKG_ROW_ID: Final = "fid"


def statcan_table_name(source: FederalSource) -> str:
    """Return the raw Iceberg table for a configured federal source."""
    try:
        return TABLES[source.source_id]
    except KeyError:
        raise IngestConfigError(
            f"no raw table configured for federal source {source.source_id!r}"
        ) from None


def configured_csduids(config: IngestionConfig) -> frozenset[str]:
    """Return the csduids of every enabled city, failing closed when empty.

    An empty set would filter every federal row away and look like a successful
    zero-row run, so it is treated as a configuration error instead.
    """
    csduids = frozenset(city.csduid for city in config.cities if city.enabled)
    if not csduids:
        raise IngestConfigError("at least one enabled city is required to filter StatCan rows")
    return csduids


def csduid_text(value: object) -> str | None:
    """Normalize a csduid from TEXT, INTEGER, or integral REAL storage."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else None
    text = str(value).strip()
    return text or None


def archive_member(handle: IO[bytes], suffix: str, *, exclude: tuple[str, ...] = ()) -> str:
    """Return the one archive member with ``suffix`` that is not excluded.

    StatCan zips ship sidecars (``Data_Sources.csv``), macOS resource forks, and
    directory entries. Reading the wrong member would silently change the raw
    schema, so anything but exactly one candidate fails closed.
    """
    try:
        with zipfile.ZipFile(handle) as archive:
            candidates = [
                info.filename
                for info in archive.infolist()
                if not info.is_dir()
                and "__MACOSX" not in PurePosixPath(info.filename).parts
                and not PurePosixPath(info.filename).name.startswith("._")
                and PurePosixPath(info.filename).name.lower().endswith(suffix)
                and PurePosixPath(info.filename).name.lower() not in exclude
            ]
    except zipfile.BadZipFile as exc:
        raise SourceFormatError(f"unreadable zip archive: {type(exc).__name__}") from None
    if len(candidates) != 1:
        raise SourceFormatError(
            f"expected exactly one {suffix} archive member, found {len(candidates)}"
        )
    return candidates[0]


def quote_identifier(name: str) -> str:
    """Quote a SQLite identifier, doubling embedded double quotes."""
    return '"' + name.replace('"', '""') + '"'
