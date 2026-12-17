"""Structured dead-letter envelope for ``property_transactions`` v1 events."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Final, Literal

from pydantic import AwareDatetime, ConfigDict, Field

from canadian_buildings.config.models import NonEmptyString, StrictModel
from canadian_buildings.config.provenance import DataOrigin

ContractVersion = Literal["property_transactions.v1"]
CONTRACT_VERSION: Final[ContractVersion] = "property_transactions.v1"
DlqErrorType = Literal[
    "malformed_json",
    "schema_validation",
    "semantic_validation",
]


class DlqErrorDetail(StrictModel):
    """One normalized Pydantic/JSON error, safe for a typed Iceberg row."""

    loc: list[str]
    msg: NonEmptyString
    type: NonEmptyString


class PropertyTransactionDlqV1(StrictModel):
    """Quarantine envelope shared by stream and backfill ingestion paths.

    ``raw_payload`` keeps the original event text (or canonical JSON for a
    mapping) so the failed event remains auditable. ``_ingested_at`` and
    ``_batch_id`` come from the ingestion context; ``_data_origin`` and
    ``_source_id`` are preserved from the payload when they are individually
    valid, otherwise the context supplies the fallback.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    raw_payload: str
    error_type: DlqErrorType
    error_details: Annotated[list[DlqErrorDetail], Field(min_length=1)]
    contract_version: ContractVersion
    ingested_at: AwareDatetime = Field(alias="_ingested_at")
    batch_id: NonEmptyString = Field(alias="_batch_id")
    data_origin: DataOrigin = Field(alias="_data_origin")
    source_id: NonEmptyString = Field(alias="_source_id")


def format_dlq_envelope(
    *,
    raw_payload: str,
    error_type: DlqErrorType,
    error_details: Sequence[DlqErrorDetail],
    batch_id: str,
    source_id: str,
    data_origin: DataOrigin,
    ingested_at: datetime,
    contract_version: ContractVersion = CONTRACT_VERSION,
) -> PropertyTransactionDlqV1:
    """Build a validated DLQ envelope.

    The caller must supply timezone-aware ``ingested_at`` and non-empty
    provenance context. Payload-derived ``data_origin`` and ``source_id`` are
    the caller's responsibility; this formatter only validates the final shape.
    """
    return PropertyTransactionDlqV1(
        raw_payload=raw_payload,
        error_type=error_type,
        error_details=list(error_details),
        contract_version=contract_version,
        ingested_at=ingested_at,
        batch_id=batch_id,
        data_origin=data_origin,
        source_id=source_id,
    )
