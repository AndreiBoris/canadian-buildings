"""Declarative Pydantic models for ingestion config and dim_data_sources rows."""

from __future__ import annotations

from collections import Counter
from datetime import date
from typing import Annotated, Literal, Self
from zoneinfo import ZoneInfo

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    model_validator,
)
from pydantic.networks import AnyHttpUrl

_HTTP_URL_ADAPTER = TypeAdapter(AnyHttpUrl)


def _validate_https_url(value: str) -> str:
    _HTTP_URL_ADAPTER.validate_python(value)
    return value


HttpsUrl = Annotated[
    str,
    StringConstraints(pattern=r"^https://[^\s]+$"),
    Field(json_schema_extra={"format": "uri"}),
    AfterValidator(_validate_https_url),
]
PaginationIntervalMs = Annotated[int, Field(ge=500, le=1000)]
SourceId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$")]
CitySlug = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$")]
Csduid = Annotated[str, StringConstraints(pattern=r"^[0-9]{7}$")]
Province = Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")]
Crs = Annotated[str, StringConstraints(pattern=r"^EPSG:[0-9]{4,6}$")]
NonEmptyString = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]
EnvVarName = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]*$")]
PositiveInt = Annotated[int, Field(ge=1)]
HttpStatusCode = Annotated[int, Field(ge=100, le=599)]
GeometryMode = Literal["oda_geocode", "native_point"]
AdapterType = Literal[
    "statcan_static_archive",
    "ckan_static_csv",
    "arcgis_rest_geojson",
]


class StrictModel(BaseModel):
    """Base model that rejects unknown YAML keys."""

    model_config = ConfigDict(extra="forbid")


class License(StrictModel):
    license_id: NonEmptyString
    license_name: NonEmptyString
    license_url: HttpsUrl
    attribution_required: bool
    attribution_text: NonEmptyString
    indicate_changes_required: bool


class ChangeDetection(StrictModel):
    use_etag: bool
    use_last_modified: bool
    signals: list[NonEmptyString] = Field(default_factory=list)
    watermark_fields: list[NonEmptyString] = Field(default_factory=list)


class CityChangeDetection(ChangeDetection):
    signals: list[NonEmptyString] = Field(min_length=1)


class RetryPolicy(StrictModel):
    max_attempts: PositiveInt
    base_delay_ms: PositiveInt
    backoff_multiplier: Annotated[float, Field(ge=1)]
    max_delay_ms: PositiveInt
    retry_status_codes: list[HttpStatusCode] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_delay_bounds(self) -> Self:
        if self.max_delay_ms < self.base_delay_ms:
            raise ValueError("max_delay_ms must be >= base_delay_ms")
        return self


class HttpDefaults(StrictModel):
    user_agent_env: EnvVarName = "APP_USER_AGENT"
    pagination_interval_ms: PaginationIntervalMs = 750
    timeout_seconds: PositiveInt = 30
    retry: RetryPolicy


class CsvOptions(StrictModel):
    encoding: NonEmptyString
    quote: NonEmptyString
    escape: NonEmptyString
    all_varchar: bool


class FederalSourceBase(StrictModel):
    source_id: SourceId
    dataset_name: NonEmptyString
    provider_name: NonEmptyString
    jurisdiction_name: NonEmptyString
    catalogue_id: NonEmptyString
    version: NonEmptyString
    release_date: date
    adapter_type: Literal["statcan_static_archive"]
    landing_url: HttpsUrl
    download_urls: list[HttpsUrl] = Field(min_length=1)
    crs: Crs
    primary_key: NonEmptyString
    csduid_vintage: PositiveInt
    change_detection: ChangeDetection
    license: License


class GpkgZipFederalSource(FederalSourceBase):
    archive_format: Literal["gpkg_zip"]


class CsvZipFederalSource(FederalSourceBase):
    archive_format: Literal["csv_zip"]
    csv_options: CsvOptions


FederalSource = Annotated[
    GpkgZipFederalSource | CsvZipFederalSource,
    Field(discriminator="archive_format"),
]


def _duplicates(values: list[str]) -> list[str]:
    counts = Counter(values)
    return sorted(value for value, count in counts.items() if count > 1)


class CkanPackage(StrictModel):
    feed_name: NonEmptyString
    package_id: NonEmptyString
    resource_id: NonEmptyString = Field(
        description="CKAN resource UUID; the only selector.",
    )
    resource_name: NonEmptyString | None = Field(
        default=None,
        description=(
            "Human-readable resource label for diagnostics only; never used for selection."
        ),
    )
    format: Literal["CSV"] = "CSV"
    enabled: bool = Field(
        default=True,
        description="Whether this feed is ingested in the current run.",
    )


class CkanEndpoint(StrictModel):
    base_url: HttpsUrl
    packages: list[CkanPackage] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_unique_packages(self) -> Self:
        if duplicates := _duplicates([package.feed_name for package in self.packages]):
            raise ValueError(f"duplicate feed_name: {', '.join(duplicates)}")
        if duplicates := _duplicates([package.resource_id for package in self.packages]):
            raise ValueError(f"duplicate resource_id: {', '.join(duplicates)}")
        return self


class CkanPagination(StrictModel):
    interval_ms: PaginationIntervalMs
    mode: Literal["single_file"] = "single_file"


class RuHeaders(StrictModel):
    usage_header: NonEmptyString
    cost_header: NonEmptyString


class ArcgisEndpoint(StrictModel):
    layer_url: HttpsUrl
    out_sr: Literal[4326] = 4326
    response_format: Literal["geojson"] = "geojson"


class ArcgisPagination(StrictModel):
    interval_ms: PaginationIntervalMs
    oid_field: NonEmptyString
    max_record_count: PositiveInt
    mode: Literal["oid_keyset_snapshot"] = "oid_keyset_snapshot"
    oid_is_monotonic_watermark: bool = Field(
        default=False,
        description=(
            "False means OBJECTID is a single-run keyset cursor, not a "
            "cross-run incremental watermark."
        ),
    )
    ru_headers: RuHeaders | None = None


class PiiFields(StrictModel):
    direct: list[NonEmptyString] = Field(default_factory=list)
    location: list[NonEmptyString] = Field(default_factory=list)
    free_text: list[NonEmptyString] = Field(default_factory=list)


class CityBase(StrictModel):
    source_id: SourceId
    city_slug: CitySlug
    city_name: NonEmptyString
    province: Province
    csduid: Csduid
    provider_name: NonEmptyString
    dataset_name: NonEmptyString
    enabled: bool = Field(
        default=True,
        description="Whether the city source is active for ingestion.",
    )
    fault_isolation: bool = Field(
        default=True,
        description="Fail one city without aborting the rest of the ingestion run.",
    )
    geometry_mode: GeometryMode
    source_timezone: ZoneInfo
    change_detection: CityChangeDetection
    pii_fields: PiiFields
    license: License


class CkanCity(CityBase):
    adapter_type: Literal["ckan_static_csv"]
    pagination: CkanPagination
    endpoint: CkanEndpoint

    @model_validator(mode="after")
    def _check_enabled_packages(self) -> Self:
        if self.enabled and not any(package.enabled for package in self.endpoint.packages):
            raise ValueError("enabled CKAN city must have at least one enabled package")
        return self


class ArcgisCity(CityBase):
    adapter_type: Literal["arcgis_rest_geojson"]
    pagination: ArcgisPagination
    endpoint: ArcgisEndpoint


City = Annotated[
    CkanCity | ArcgisCity,
    Field(discriminator="adapter_type"),
]


class HttpDefaultsFile(StrictModel):
    model_config = ConfigDict(extra="forbid", title="http_defaults.yaml")

    schema_version: Literal[1] = 1
    http_defaults: HttpDefaults


class FederalSourcesFile(StrictModel):
    model_config = ConfigDict(extra="forbid", title="federal_sources.yaml")

    schema_version: Literal[1] = 1
    federal_sources: list[FederalSource] = Field(min_length=1)


class CitiesFile(StrictModel):
    model_config = ConfigDict(extra="forbid", title="cities.yaml")

    schema_version: Literal[1] = 1
    cities: list[City] = Field(min_length=1)


class IngestionConfig(StrictModel):
    http_defaults: HttpDefaults
    federal_sources: list[FederalSource] = Field(min_length=1)
    cities: list[City] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_unique_keys(self) -> Self:
        source_ids = [source.source_id for source in (*self.federal_sources, *self.cities)]
        if duplicates := _duplicates(source_ids):
            raise ValueError(f"duplicate source_id: {', '.join(duplicates)}")

        csduids = [city.csduid for city in self.cities]
        if duplicates := _duplicates(csduids):
            raise ValueError(f"duplicate csduid: {', '.join(duplicates)}")

        city_slugs = [city.city_slug for city in self.cities]
        if duplicates := _duplicates(city_slugs):
            raise ValueError(f"duplicate city_slug: {', '.join(duplicates)}")

        return self


class DimDataSourceBase(StrictModel):
    source_id: SourceId
    jurisdiction_name: NonEmptyString
    provider_name: NonEmptyString
    dataset_name: NonEmptyString
    adapter_type: AdapterType
    source_url: HttpsUrl
    license_id: NonEmptyString
    license_name: NonEmptyString
    license_url: HttpsUrl
    attribution_required: bool
    attribution_text: NonEmptyString
    indicate_changes_required: bool
    is_active: bool


class FederalDimDataSource(DimDataSourceBase):
    jurisdiction_level: Literal["federal"]
    csduid: None = None


class MunicipalDimDataSource(DimDataSourceBase):
    jurisdiction_level: Literal["municipal"]
    csduid: Csduid


DimDataSource = Annotated[
    FederalDimDataSource | MunicipalDimDataSource,
    Field(discriminator="jurisdiction_level"),
]
