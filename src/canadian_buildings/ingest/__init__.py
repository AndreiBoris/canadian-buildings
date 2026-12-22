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
    SourceFormatError,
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
from .municipal import (
    ArcgisGeoJsonAdapter,
    CkanStaticCsvAdapter,
    build_adapter,
    municipal_table_name,
    register_builtin_adapters,
)
from .registry import get_adapter, register_adapter, registered_adapters
from .runner import RunSummary, SourceResult, new_batch_id, run_sources, utcnow
from .statcan import (
    StatcanOdaAdapter,
    StatcanOdbAdapter,
    register_statcan_adapters,
    statcan_table_name,
)

__all__ = [
    "ENVELOPE_COLUMNS",
    "ENVELOPE_FIELDS",
    "INGEST_NAMESPACE",
    "LANDING_SCHEMA_VERSION",
    "AdapterBatch",
    "AdapterContext",
    "ArcgisGeoJsonAdapter",
    "CkanStaticCsvAdapter",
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
    "SourceFormatError",
    "SourceResult",
    "SourceSpec",
    "StatcanOdaAdapter",
    "StatcanOdbAdapter",
    "TrackAAdapter",
    "TrackADataOrigin",
    "apply_envelope",
    "build_adapter",
    "build_raw_iceberg_destination",
    "default_pipelines_dir",
    "ensure_dlt_runtime_env",
    "get_adapter",
    "http_policy",
    "landing_prefix",
    "municipal_table_name",
    "new_batch_id",
    "register_adapter",
    "register_builtin_adapters",
    "register_statcan_adapters",
    "registered_adapters",
    "resolve_data_mode",
    "resolve_pipelines_dir",
    "run_sources",
    "statcan_table_name",
    "utcnow",
    "write_rows",
]
