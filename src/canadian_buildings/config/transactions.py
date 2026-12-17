"""Core v1 ``property_transactions`` event contract."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Annotated, Any, Literal, Self

from pydantic import AwareDatetime, BeforeValidator, Field, StringConstraints, model_validator
from pydantic_core import PydanticCustomError

from .models import NonEmptyString, StrictModel
from .provenance import ProvenanceModel

TransactionStatus = Literal["LISTED", "CONDITIONAL", "CLOSED", "REGISTERED"]
OdbId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
PiiString = Annotated[NonEmptyString, Field(json_schema_extra={"x-pii": True})]
EmailAddress = Annotated[str, StringConstraints(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")]


def _reject_non_numeric(value: Any) -> Any:
    # Pydantic's lax mode accepts numeric strings; JSON Schema does not.
    if isinstance(value, (bool, str, bytes, bytearray)):
        raise PydanticCustomError("number_type", "Input should be a valid number")
    return value


def _reject_numeric_datetime(value: Any) -> Any:
    # JSON Schema date-time is a string; allow only strings and datetime objects.
    if value is None or isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise PydanticCustomError("datetime_type", "Input should be an ISO 8601 string")
    try:
        float(value)
    except ValueError:
        return value
    raise PydanticCustomError("datetime_type", "Input should be an ISO 8601 string")


JsonNumber = BeforeValidator(_reject_non_numeric)
JsonDatetime = BeforeValidator(_reject_numeric_datetime)


class PropertyParty(StrictModel):
    name: PiiString
    ownership_pct: Annotated[float, Field(gt=0, le=100, allow_inf_nan=False), JsonNumber]


class PropertyGrantee(PropertyParty):
    email: Annotated[EmailAddress, Field(json_schema_extra={"x-pii": True})]


class PropertyEncumbrance(StrictModel):
    type: NonEmptyString
    holder: NonEmptyString
    amount_cad: Annotated[int, Field(ge=0), JsonNumber] | None = None


class PropertyTransactionV1(ProvenanceModel):
    transaction_id: NonEmptyString
    odb_id: OdbId
    owner_id: PiiString
    status: TransactionStatus
    sale_price_cad: Annotated[int, Field(ge=0), JsonNumber]
    grantors: list[PropertyParty] = Field(min_length=1)
    grantees: list[PropertyGrantee]
    encumbrances: list[PropertyEncumbrance]
    event_ts: Annotated[AwareDatetime, JsonDatetime] | None = None
    deed_covenants_or_notes: str | None = None

    @model_validator(mode="after")
    def _check_grantee_ownership_sum(self) -> Self:
        if self.grantees and not math.isclose(
            sum(grantee.ownership_pct for grantee in self.grantees),
            100.0,
            abs_tol=1e-6,
        ):
            raise ValueError("grantee ownership_pct values must sum to 100")
        return self
