"""Toronto CKAN static-CSV adapter.

The adapter selects each configured feed by its pinned CKAN ``resource_id``
through ``package_show`` and hands the selected URL to the shared landing
cache. Rows stay verbatim; only the feed-level ``_source_url`` differs between
Active, Cleared, and the optional historical archive.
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
from canadian_buildings.ingest.http import safe_url
from canadian_buildings.ingest.landing import LandingObject

from .common import municipal_table_name


class CkanStaticCsvAdapter:
    """Read Toronto's configured CKAN static CSV feeds through ``landing/``."""

    def __init__(self, city: CkanCity) -> None:
        self.city = city

    def registration_identity(self) -> tuple[object, ...]:
        """Return the config that must not change while this source is live."""
        return (type(self), self.city)

    def registration_key(self) -> tuple[object, ...]:
        """Return the full registration key, including derived filters."""
        return self.registration_identity()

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
        """Yield one batch per enabled CKAN feed."""
        enabled_packages = [package for package in self.city.endpoint.packages if package.enabled]
        if not enabled_packages:
            raise IngestConfigError(f"CKAN city {self.city.source_id!r} has no enabled packages")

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

        # Resolve every feed before downloading any of them. A bad Cleared or
        # historical resource must not leave Active bytes in landing/.
        resource_urls = [
            self._resolve_csv_resource(context, package) for package in enabled_packages
        ]
        resolved_by_url: dict[str, str] = {}
        for package, resource_url in zip(enabled_packages, resource_urls, strict=True):
            previous = resolved_by_url.get(resource_url)
            if previous is not None:
                raise IngestConfigError(
                    f"CKAN feeds {previous!r} and {package.feed_name!r} resolved to "
                    f"the same URL {safe_url(resource_url)!r}"
                )
            resolved_by_url[resource_url] = package.feed_name

        feeds: list[tuple[str, LandingObject]] = [
            (
                resource_url,
                context.landing.fetch(self.city.source_id, resource_url),
            )
            for resource_url in resource_urls
        ]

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

        resource = _select_resource(package, resources)
        return str(resource["url"]).strip()


def _resource_label(package: CkanPackage) -> str:
    if package.resource_name is None:
        return package.feed_name
    return f"{package.feed_name} ({package.resource_name})"


def _select_resource(
    package: CkanPackage,
    resources: list[Any],
) -> Mapping[str, Any]:
    label = _resource_label(package)
    matches: list[Mapping[str, Any]] = [
        resource
        for resource in resources
        if isinstance(resource, dict)
        and isinstance(resource.get("id"), str)
        and resource["id"].strip() == package.resource_id
    ]
    if not matches:
        raise IngestConfigError(
            f"CKAN package {package.package_id!r} has no resource "
            f"{package.resource_id!r} for feed {label!r}"
        )
    if len(matches) > 1:
        raise IngestConfigError(
            f"CKAN package {package.package_id!r} returned {len(matches)} resources "
            f"for resource_id {package.resource_id!r} (feed {label!r})"
        )

    resource = matches[0]
    resource_format = resource.get("format")
    if not isinstance(resource_format, str) or resource_format.strip().upper() != package.format:
        raise IngestConfigError(
            f"CKAN resource {package.resource_id!r} for feed {label!r} is not CSV "
            f"(format={resource_format!r})"
        )
    url = resource.get("url")
    if not isinstance(url, str) or not url.strip():
        raise IngestConfigError(
            f"CKAN resource {package.resource_id!r} for feed {label!r} has no URL"
        )
    return resource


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
