"""Toronto CKAN static-CSV adapter.

The adapter resolves each configured package's current CSV resource through
``package_show`` and hands the URL to the shared landing cache. Rows stay
verbatim; only the feed-level ``_source_url`` differs between Active and
Cleared.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Iterator, Mapping
from typing import IO, Any
from urllib.parse import urlencode

from canadian_buildings.config.fixtures import fixture_path
from canadian_buildings.config.models import CkanCity, CkanPackage
from canadian_buildings.ingest.adapters import AdapterBatch, AdapterContext, SourceSpec
from canadian_buildings.ingest.errors import IngestConfigError, IngestError
from canadian_buildings.ingest.landing import LandingObject

from .common import municipal_table_name


class CkanStaticCsvAdapter:
    """Read Toronto's Active and Cleared static CSV feeds through ``landing/``."""

    def __init__(self, city: CkanCity) -> None:
        self.city = city

    def spec(self) -> SourceSpec:
        """Return the source identity and raw target table."""
        return SourceSpec(
            source_id=self.city.source_id,
            source_url=self.city.endpoint.base_url,
            table_name=municipal_table_name(self.city),
            city=self.city.city_slug,
            uses_landing=True,
        )

    def batches(self, context: AdapterContext) -> Iterable[AdapterBatch]:
        """Yield one batch per configured CKAN feed."""
        if context.offline:
            return [
                AdapterBatch(
                    source_url=context.spec.source_url,
                    rows=self._fixture_rows(context),
                )
            ]

        if context.http is None or context.landing is None:
            raise IngestConfigError(
                f"live CKAN adapter for {self.city.source_id!r} requires http and landing"
            )

        feeds: list[tuple[str, LandingObject]] = []
        for package in self.city.endpoint.packages:
            resource_url = self._resolve_csv_resource(context, package)
            landing = context.landing.fetch(self.city.source_id, resource_url)
            feeds.append((resource_url, landing))

        return [
            AdapterBatch(
                source_url=resource_url,
                rows=self._cached_rows(context, landing),
            )
            for resource_url, landing in feeds
        ]

    def _fixture_rows(self, context: AdapterContext) -> Iterator[dict[str, Any]]:
        path = fixture_path(context.spec.source_id, fixtures_root=context.fixtures_root)

        def rows() -> Iterator[dict[str, Any]]:
            with path.open("rb") as handle:
                yield from _csv_rows(handle, source_id=context.spec.source_id)

        return rows()

    def _cached_rows(
        self,
        context: AdapterContext,
        landing: LandingObject,
    ) -> Iterator[dict[str, Any]]:
        if context.landing is None:
            raise IngestConfigError(
                f"live CKAN adapter for {self.city.source_id!r} requires landing"
            )

        def rows() -> Iterator[dict[str, Any]]:
            # The handle must stay open while dlt consumes the generator; the
            # context manager closes and unlinks the spooled temp file on exit.
            with context.landing.open(landing) as handle:
                yield from _csv_rows(handle, source_id=context.spec.source_id)

        return rows()

    def _resolve_csv_resource(
        self,
        context: AdapterContext,
        package: CkanPackage,
    ) -> str:
        if context.http is None:
            raise IngestConfigError(f"live CKAN adapter for {self.city.source_id!r} requires http")

        query = urlencode({"id": package.package_id})
        url = f"{self.city.endpoint.base_url}/package_show?{query}"
        response = context.http.request(
            url,
            pacing_interval_ms=self.city.pagination.interval_ms,
        )
        try:
            payload = response.json()
        except ValueError:
            raise IngestConfigError(
                f"CKAN package_show returned invalid JSON for {package.feed_name!r}"
            ) from None

        if not isinstance(payload, dict) or payload.get("success") is False:
            raise IngestConfigError(
                f"CKAN package_show failed for {package.feed_name!r} ({package.package_id!r})"
            )

        result = payload.get("result")
        resources = result.get("resources") if isinstance(result, dict) else None
        if not isinstance(resources, list):
            raise IngestConfigError(f"CKAN package {package.package_id!r} has no resource list")

        candidates = [
            resource
            for resource in resources
            if isinstance(resource, dict)
            and str(resource.get("format") or "").strip().upper() == "CSV"
            and isinstance(resource.get("url"), str)
            and resource["url"].strip()
        ]
        if not candidates:
            raise IngestConfigError(f"CKAN package {package.package_id!r} has no CSV resource")

        # The Cleared package also exposes a historical 2000-2016 archive. A
        # current resource may have a null last_modified, so exclude historical
        # resources by name before comparing timestamps.
        current = [resource for resource in candidates if not _is_historical(resource)]
        if not current:
            raise IngestConfigError(
                f"CKAN package {package.package_id!r} has no current CSV resource"
            )
        chosen = max(current, key=_resource_sort_key)
        return str(chosen["url"]).strip()


def _csv_rows(handle: IO[bytes], *, source_id: str) -> Iterator[dict[str, Any]]:
    wrapper = io.TextIOWrapper(handle, encoding="utf-8-sig", newline="")
    try:
        reader = csv.DictReader(wrapper)
        for row in reader:
            if None in row:
                raise IngestError(f"CSV feed for {source_id!r} contains extra columns")
            yield dict(row)
    except (csv.Error, UnicodeDecodeError) as exc:
        raise IngestError(
            f"failed to parse CSV feed for {source_id!r}: {type(exc).__name__}"
        ) from None
    finally:
        # Do not close the underlying handle here: LandingCache.open() owns it.
        wrapper.detach()


def _is_historical(resource: Mapping[str, Any]) -> bool:
    # Descriptions are free text and may mention the archive on a current
    # resource, so only the resource name and URL identify the archive.
    text = " ".join(str(resource.get(key) or "") for key in ("name", "url")).casefold()
    return "historical" in text or "2000-2016" in text or "2000\u20132016" in text


def _resource_sort_key(resource: Mapping[str, Any]) -> tuple[str, str]:
    timestamp = resource.get("last_modified") or resource.get("created") or ""
    return (str(timestamp), str(resource.get("url") or ""))
