"""StatCan ODA v1 (Ontario) source ingest adapter.

ODA is a zipped UTF-8 CSV of addresses. Rows are kept verbatim as strings
(``all_varchar``), so zero-padded ``id`` values and non-numeric ``street_no``
survive untouched; only the csduid filter and the per-archive ``_source_url``
are applied here.
"""

from __future__ import annotations

import csv
import io
import zipfile
import zlib
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import IO

from canadian_buildings.config.fixtures import fixture_path
from canadian_buildings.config.models import CsvZipFederalSource, FederalSource
from canadian_buildings.ingest.adapters import AdapterBatch, AdapterContext, SourceSpec
from canadian_buildings.ingest.errors import IngestConfigError, SourceFormatError
from canadian_buildings.ingest.landing import LandingCache, LandingObject

from .common import archive_member, csduid_text, statcan_table_name


class StatcanOdaAdapter:
    """Read Ontario ODA address rows filtered to the active csduids."""

    def __init__(self, source: FederalSource, csduids: frozenset[str]) -> None:
        if not isinstance(source, CsvZipFederalSource):
            raise IngestConfigError(
                f"ODA adapter requires a csv_zip source; got {source.archive_format!r}"
            )
        self.source = source
        self.csduids = csduids

    def registration_identity(self) -> tuple[object, ...]:
        """Return the source config that must not change while this source is live."""
        return (type(self), self.source)

    def registration_key(self) -> tuple[object, ...]:
        """Return the full registration key, including the enabled-city filter."""
        return (*self.registration_identity(), self.csduids)

    def spec(self) -> SourceSpec:
        """Return the source identity and raw target table."""
        return SourceSpec(
            source_id=self.source.source_id,
            source_url=self.source.landing_url,
            table_name=statcan_table_name(self.source),
            city=None,
            uses_landing=True,
        )

    def batches(self, context: AdapterContext) -> Iterable[AdapterBatch]:
        """Yield one batch per upstream archive (ODA ships a single URL)."""
        if context.offline:
            path = fixture_path(self.source.source_id, fixtures_root=context.fixtures_root)
            return [AdapterBatch(source_url=self.source.landing_url, rows=self._fixture_rows(path))]

        if context.landing is None:
            raise IngestConfigError(
                f"live ODA adapter for {self.source.source_id!r} requires a landing cache"
            )
        # Fetch every archive before yielding rows so a bad URL fails before any
        # batch is extracted, and reuse the cache's conditional download.
        landings = [
            (url, context.landing.fetch(self.source.source_id, url))
            for url in self.source.download_urls
        ]
        return [
            AdapterBatch(source_url=url, rows=self._archive_rows(context.landing, landing))
            for url, landing in landings
        ]

    def _archive_rows(
        self,
        cache: LandingCache,
        landing: LandingObject,
    ) -> Iterator[dict[str, str]]:
        with cache.open(landing) as handle:
            member = archive_member(handle, ".csv", exclude=("data_sources.csv",))
            try:
                with (
                    zipfile.ZipFile(handle) as archive,
                    archive.open(member) as raw,
                    io.TextIOWrapper(
                        raw,
                        encoding=_encoding(self.source.csv_options.encoding),
                        newline="",
                    ) as stream,
                ):
                    yield from _csv_rows(stream, self.source, self.csduids)
            except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
                raise SourceFormatError(f"unreadable ODA archive: {type(exc).__name__}") from None

    def _fixture_rows(self, path: Path) -> Iterator[dict[str, str]]:
        if not path.is_file():
            raise SourceFormatError(f"missing ODA fixture {path.name}")
        with path.open(
            "r",
            encoding=_encoding(self.source.csv_options.encoding),
            newline="",
        ) as stream:
            yield from _csv_rows(stream, self.source, self.csduids)


def _encoding(configured: str) -> str:
    """Normalize UTF-8 to ``utf-8-sig`` so a BOM cannot rename the first column."""
    normalized = configured.strip().lower().replace("_", "-")
    return "utf-8-sig" if normalized == "utf-8" else configured


def _csv_rows(
    stream: IO[str],
    source: CsvZipFederalSource,
    csduids: frozenset[str],
) -> Iterator[dict[str, str]]:
    options = source.csv_options
    if not options.all_varchar:
        raise IngestConfigError(f"{source.source_id!r} requires csv_options.all_varchar")
    # DuckDB treats quote == escape as doubling the quote character, which is
    # Python's ``doublequote``; any other escape maps to ``escapechar``.
    doublequote = options.escape == options.quote
    reader = csv.DictReader(
        stream,
        delimiter=",",
        quotechar=options.quote,
        doublequote=doublequote,
        escapechar=None if doublequote else options.escape,
    )
    # ``fieldnames`` reads and decodes the first stream buffer, so the check
    # must sit inside the guarded block: a non-UTF-8 header raises here, not
    # only during row iteration.
    try:
        if not reader.fieldnames or "csduid" not in reader.fieldnames:
            raise SourceFormatError(f"{source.source_id!r} CSV is missing the csduid column")
        for row in reader:
            clean: dict[str, str] = {}
            for key, value in row.items():
                if key is None or value is None:
                    raise SourceFormatError(
                        f"{source.source_id!r} CSV row has the wrong field count"
                    )
                clean[key] = value
            if csduid_text(clean.get("csduid")) not in csduids:
                continue
            yield clean
    except (csv.Error, UnicodeDecodeError, zipfile.BadZipFile, zlib.error, EOFError) as exc:
        raise SourceFormatError(f"unreadable ODA CSV: {type(exc).__name__}") from None
