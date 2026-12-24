"""Shared source ingest runtime for municipal and StatCan raw feeds.

Built-in adapters are constructed declaratively and reconciled by
``sync_registry``; every adapter reuses one raw-Iceberg writer, one
``landing/`` cache, one provenance envelope, and one offline-capable runner.
"""

from .adapters import AdapterBatch, AdapterContext, SourceAdapter, SourceSpec
from .builtin import build_builtin_adapters
from .envelope import (
    ENVELOPE_COLUMNS,
    ENVELOPE_FIELDS,
    EnvelopeContext,
    SourceDataOrigin,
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
)
from .registry import get_adapter, register_adapter, registered_adapters, sync_registry
from .runner import RunSummary, SourceResult, new_batch_id, run_sources, utcnow
from .statcan import (
    StatcanOdaAdapter,
    StatcanOdbAdapter,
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
    "SourceAdapter",
    "SourceDataOrigin",
    "SourceFormatError",
    "SourceResult",
    "SourceSpec",
    "StatcanOdaAdapter",
    "StatcanOdbAdapter",
    "apply_envelope",
    "build_adapter",
    "build_builtin_adapters",
    "build_raw_iceberg_destination",
    "default_pipelines_dir",
    "ensure_dlt_runtime_env",
    "get_adapter",
    "http_policy",
    "landing_prefix",
    "municipal_table_name",
    "new_batch_id",
    "register_adapter",
    "registered_adapters",
    "resolve_data_mode",
    "resolve_pipelines_dir",
    "run_sources",
    "statcan_table_name",
    "sync_registry",
    "utcnow",
    "write_rows",
]
