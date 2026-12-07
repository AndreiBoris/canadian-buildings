"""Core v1 ``property_transactions`` event contract."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, StringConstraints

from .models import NonEmptyString, StrictModel
from .provenance import ProvenanceModel

TransactionStatus = Literal["LISTED", "CONDITIONAL", "CLOSED", "REGISTERED"]
OdbId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]


class PropertyParty(StrictModel):
    name: NonEmptyString
    ownership_pct: Annotated[float, Field(ge=0, le=100)]


class PropertyEncumbrance(StrictModel):
    type: NonEmptyString
    holder: NonEmptyString
    amount_cad: Annotated[int, Field(ge=0)] | None = None


class PropertyTransactionV1(ProvenanceModel):
    transaction_id: NonEmptyString
    odb_id: OdbId
    status: TransactionStatus
    sale_price_cad: Annotated[int, Field(ge=0)]
    grantors: list[PropertyParty] = Field(min_length=1)
    grantees: list[PropertyParty]
    encumbrances: list[PropertyEncumbrance]
    event_ts: AwareDatetime | None = None
    deed_covenants_or_notes: str | None = None
