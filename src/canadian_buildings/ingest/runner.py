"""Per-source Track A execution with fault isolation.

One failing source is recorded in the run summary and never aborts the healthy
ones. The catalog is opened once per run; if it cannot be opened, every source
is reported failed rather than silently skipped.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal

import httpx

from canadian_buildings.config import IngestionConfig, fixtures_dir
from canadian_buildings.lakehouse.redaction import redact_secrets
from canadian_buildings.lakehouse.settings import LakehouseSettings

from .adapters import AdapterContext, TrackAAdapter
from .envelope import EnvelopeContext, TrackADataOrigin
from .http import HttpClient, http_policy
from .iceberg_destination import (
    INGEST_NAMESPACE,
    RawIcebergDestination,
    build_raw_iceberg_destination,
    ensure_dlt_runtime_env,
    write_rows,
)
from .landing import LandingCache
from .modes import DataMode

SUMMARY_SCHEMA_VERSION: Final = 1


def utcnow() -> datetime:
    """Return the current time as a timezone-aware UTC datetime."""
    return datetime.now(UTC)


def new_batch_id(source_id: str) -> str:
    """Return a fresh batch identifier shared by every row of one source run."""
    return f"batch-{uuid.uuid4().hex}"


@dataclass(frozen=True)
class SourceResult:
    """Outcome of one source, safe to serialize and print."""

    source_id: str
    status: Literal["succeeded", "failed"]
    table: str | None
    rows: int
    batch_id: str | None
    landing: tuple[dict[str, Any], ...]
    error: str | None


@dataclass(frozen=True)
class RunSummary:
    """Structured, machine-readable outcome of one CLI run."""

    schema_version: int
    mode: DataMode
    namespace: str
    results: tuple[SourceResult, ...]

    @property
    def failed(self) -> bool:
        """Return whether any source failed."""
        return any(result.status == "failed" for result in self.results)

    def to_json(self) -> str:
        """Serialize the summary as one stable JSON object."""
        return json.dumps(
            {
                "schema_version": self.schema_version,
                "mode": self.mode,
                "namespace": self.namespace,
                "results": [
                    {
                        "source_id": result.source_id,
                        "status": result.status,
                        "table": result.table,
                        "rows": result.rows,
                        "batch_id": result.batch_id,
                        "landing": list(result.landing),
                        "error": result.error,
                    }
                    for result in self.results
                ],
            },
            sort_keys=True,
        )


def _describe(exc: Exception, settings: LakehouseSettings) -> str:
    detail = redact_secrets(str(exc), settings).strip()
    message = type(exc).__name__
    return f"{message}: {detail}" if detail else message


def _failed(
    source_id: str,
    *,
    batch_id: str | None,
    table: str | None,
    error: str,
) -> SourceResult:
    return SourceResult(
        source_id=source_id,
        status="failed",
        table=table,
        rows=0,
        batch_id=batch_id,
        landing=(),
        error=error,
    )


def run_sources(
    adapters: Sequence[TrackAAdapter],
    *,
    config: IngestionConfig,
    settings: LakehouseSettings,
    mode: DataMode,
    pipelines_dir: Path,
    namespace: str = INGEST_NAMESPACE,
    environ: Mapping[str, str] | None = None,
    destination_factory: Callable[..., RawIcebergDestination] = build_raw_iceberg_destination,
    landing_factory: Callable[..., LandingCache] = LandingCache,
    http_factory: Callable[..., HttpClient] = HttpClient,
    transport: httpx.BaseTransport | None = None,
    now: Callable[[], datetime] = utcnow,
    batch_id_factory: Callable[[str], str] = new_batch_id,
    sleep: Callable[[float], None] = time.sleep,
) -> RunSummary:
    """Run every adapter, isolating failures per source.

    ``pipelines_dir`` is validated by the CLI; the dlt environment is pinned
    here so every caller (CLI or tests) gets the same state isolation and
    telemetry guarantee.
    """
    env = os.environ if environ is None else environ
    ensure_dlt_runtime_env(pipelines_dir)
    data_origin: TrackADataOrigin = "synthetic" if mode == "fixtures" else "real"

    http: HttpClient | None = None
    if mode == "live":
        http = http_factory(
            http_policy(config.http_defaults, env),
            transport=transport,
            sleep=sleep,
        )

    destination: RawIcebergDestination | None = None
    catalog_error: str | None = None
    try:
        try:
            destination = destination_factory(settings, namespace)
        except Exception as exc:
            catalog_error = _describe(exc, settings)

        results: list[SourceResult] = []
        for adapter in adapters:
            results.append(
                _run_one(
                    adapter,
                    destination=destination,
                    catalog_error=catalog_error,
                    settings=settings,
                    mode=mode,
                    data_origin=data_origin,
                    http=http,
                    landing_factory=landing_factory,
                    pipelines_dir=pipelines_dir,
                    now=now,
                    batch_id_factory=batch_id_factory,
                )
            )
        return RunSummary(
            schema_version=SUMMARY_SCHEMA_VERSION,
            mode=mode,
            namespace=namespace,
            results=tuple(results),
        )
    finally:
        if http is not None:
            with contextlib.suppress(Exception):
                http.close()
        if destination is not None:
            with contextlib.suppress(Exception):
                destination.catalog.close()


def _run_one(
    adapter: TrackAAdapter,
    *,
    destination: RawIcebergDestination | None,
    catalog_error: str | None,
    settings: LakehouseSettings,
    mode: DataMode,
    data_origin: TrackADataOrigin,
    http: HttpClient | None,
    landing_factory: Callable[..., LandingCache],
    pipelines_dir: Path,
    now: Callable[[], datetime],
    batch_id_factory: Callable[[str], str],
) -> SourceResult:
    spec = adapter.spec()
    batch_id = batch_id_factory(spec.source_id)
    cache: LandingCache | None = None
    try:
        if catalog_error is not None or destination is None:
            return _failed(
                spec.source_id,
                batch_id=batch_id,
                table=spec.table_name,
                error=catalog_error or "Iceberg catalog is unavailable",
            )
        if mode == "live" and spec.uses_landing:
            cache = landing_factory(settings, http=http)
        context = AdapterContext(
            spec=spec,
            offline=mode == "fixtures",
            data_origin=data_origin,
            batch_id=batch_id,
            ingested_at=now(),
            http=http,
            landing=cache,
            fixtures_root=fixtures_dir(),
        )
        envelope = EnvelopeContext(
            ingested_at=context.ingested_at,
            source_url=spec.source_url,
            source_id=spec.source_id,
            batch_id=batch_id,
            city=spec.city,
            data_origin=data_origin,
        )
        rows = write_rows(
            destination,
            adapter.batches(context),
            table_name=spec.table_name,
            envelope=envelope,
            pipelines_dir=pipelines_dir,
            pipeline_name=f"track_a_{spec.source_id}",
        )
        return SourceResult(
            source_id=spec.source_id,
            status="succeeded",
            table=spec.table_name,
            rows=rows,
            batch_id=batch_id,
            landing=tuple(item.as_summary() for item in cache.fetches()) if cache else (),
            error=None,
        )
    except Exception as exc:
        return _failed(
            spec.source_id,
            batch_id=batch_id,
            table=spec.table_name,
            error=_describe(exc, settings),
        )
    finally:
        if cache is not None:
            cache.close()
