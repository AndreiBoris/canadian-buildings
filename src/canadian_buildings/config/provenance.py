"""Shared provenance and chaos metadata for event contracts."""

from __future__ import annotations

from typing import Literal, Self

from pydantic import ConfigDict, Field, model_validator

from .models import NonEmptyString, StrictModel

DataOrigin = Literal[
    "real_data",
    "synthetic_stream",
    "synthetic_fixture",
    "chaos_injected",
]
ChaosMode = Literal["duplicate", "late-arriving", "bad-schema"]


class ProvenanceModel(StrictModel):
    """Common ``_``-prefixed provenance fields for chaos-taggable events."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    data_origin: DataOrigin = Field(alias="_data_origin")
    batch_id: NonEmptyString = Field(alias="_batch_id")
    chaos_mode: ChaosMode | None = Field(default=None, alias="_chaos_mode")

    @model_validator(mode="after")
    def _check_chaos_mode(self) -> Self:
        if self.data_origin == "chaos_injected" and self.chaos_mode is None:
            raise ValueError("_chaos_mode is required when _data_origin is chaos_injected")
        if self.data_origin != "chaos_injected" and self.chaos_mode is not None:
            raise ValueError("_chaos_mode is only valid when _data_origin is chaos_injected")
        return self
