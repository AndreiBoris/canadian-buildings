"""Project a validated source config into dim_data_sources rows."""

from __future__ import annotations

from typing import Any

from .models import (
    CkanCity,
    DimDataSource,
    FederalDimDataSource,
    IngestionConfig,
    License,
    MunicipalDimDataSource,
)


def _license_fields(license: License) -> dict[str, Any]:
    return license.model_dump()


def project_dim_data_sources(config: IngestionConfig) -> list[DimDataSource]:
    rows: list[DimDataSource] = []

    for source in config.federal_sources:
        rows.append(
            FederalDimDataSource.model_validate(
                {
                    "source_id": source.source_id,
                    "jurisdiction_level": "federal",
                    "jurisdiction_name": source.jurisdiction_name,
                    "csduid": None,
                    "provider_name": source.provider_name,
                    "dataset_name": source.dataset_name,
                    "adapter_type": source.adapter_type,
                    "source_url": source.landing_url,
                    "is_active": True,
                    **_license_fields(source.license),
                }
            )
        )

    for city in config.cities:
        if isinstance(city, CkanCity):
            source_url = city.endpoint.base_url
        else:
            source_url = city.endpoint.layer_url

        rows.append(
            MunicipalDimDataSource.model_validate(
                {
                    "source_id": city.source_id,
                    "jurisdiction_level": "municipal",
                    "jurisdiction_name": city.city_name,
                    "csduid": city.csduid,
                    "provider_name": city.provider_name,
                    "dataset_name": city.dataset_name,
                    "adapter_type": city.adapter_type,
                    "source_url": source_url,
                    "is_active": city.enabled,
                    **_license_fields(city.license),
                }
            )
        )

    return rows
