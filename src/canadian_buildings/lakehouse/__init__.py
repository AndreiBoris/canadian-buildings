"""Runtime lakehouse settings and reusable client factories."""

from .clients import (
    DUCKDB_CATALOG_ALIAS,
    LakehouseClientError,
    get_duckdb_connection,
    get_iceberg_catalog,
    get_s3_client,
)
from .settings import (
    BUCKET_LANDING,
    BUCKET_SERVING,
    BUCKET_WAREHOUSE,
    CATALOG_URI,
    RUNTIME_KEY_ENV_NAMES,
    RUNTIME_ROLES,
    S3_ENDPOINT,
    S3_REGION,
    BucketNames,
    CatalogSettings,
    LakehouseSettings,
    S3Role,
    ScopedKey,
    validate_s3_endpoint,
)

__all__ = [
    "BUCKET_LANDING",
    "BUCKET_SERVING",
    "BUCKET_WAREHOUSE",
    "CATALOG_URI",
    "DUCKDB_CATALOG_ALIAS",
    "RUNTIME_KEY_ENV_NAMES",
    "RUNTIME_ROLES",
    "S3_ENDPOINT",
    "S3_REGION",
    "BucketNames",
    "CatalogSettings",
    "LakehouseClientError",
    "LakehouseSettings",
    "S3Role",
    "ScopedKey",
    "get_duckdb_connection",
    "get_iceberg_catalog",
    "get_s3_client",
    "validate_s3_endpoint",
]
