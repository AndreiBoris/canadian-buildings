"""Shared Track A ingestion runtime for municipal and StatCan raw feeds.

Adapters (``#99``/``#100``) register here and reuse one raw-Iceberg writer, one
``landing/`` cache, one provenance envelope, and one offline-capable runner.
"""

from .adapters import AdapterBatch, AdapterContext, SourceSpec, TrackAAdapter
from .envelope import (
    ENVELOPE_COLUMNS,
    ENVELOPE_FIELDS,
    EnvelopeContext,
    TrackADataOrigin,
    apply_envelope,
)
from .errors import (
    DestinationError,
    EnvelopeCollisionError,
    HttpError,
    IngestConfigError,
    IngestError,
    LandingCacheError,
    OfflineModeError,
)
from .http import HttpClient, HttpPolicy, http_policy
from .iceberg_destination import (
    INGEST_NAMESPACE,
    RawIcebergDestination,
    build_raw_iceberg_destination,
    default_pipelines_dir,
    ensure_dlt_runtime_env,
    resolve_pipelines_dir,
    write_rows,
)
from .landing import LANDING_SCHEMA_VERSION, LandingCache, LandingObject, landing_prefix
from .modes import DataMode, resolve_data_mode
from .registry import get_adapter, register_adapter, registered_adapters
from .runner import RunSummary, SourceResult, new_batch_id, run_sources, utcnow

__all__ = [
    "ENVELOPE_COLUMNS",
    "ENVELOPE_FIELDS",
    "INGEST_NAMESPACE",
    "LANDING_SCHEMA_VERSION",
    "AdapterBatch",
    "AdapterContext",
    "DataMode",
    "DestinationError",
    "EnvelopeCollisionError",
    "EnvelopeContext",
    "HttpClient",
    "HttpError",
    "HttpPolicy",
    "IngestConfigError",
    "IngestError",
    "LandingCache",
    "LandingCacheError",
    "LandingObject",
    "OfflineModeError",
    "RawIcebergDestination",
    "RunSummary",
    "SourceResult",
    "SourceSpec",
    "TrackAAdapter",
    "TrackADataOrigin",
    "apply_envelope",
    "build_raw_iceberg_destination",
    "default_pipelines_dir",
    "ensure_dlt_runtime_env",
    "get_adapter",
    "http_policy",
    "landing_prefix",
    "new_batch_id",
    "register_adapter",
    "registered_adapters",
    "resolve_data_mode",
    "resolve_pipelines_dir",
    "run_sources",
    "utcnow",
    "write_rows",
]
