"""Generate committed JSON Schemas from the Pydantic contract models."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from .models import (
    CitiesFile,
    DimDataSource,
    FederalSourcesFile,
    HttpDefaultsFile,
)
from .transactions import PropertyTransactionV1

SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACTS_DIR = REPO_ROOT / "contracts"


def http_defaults_schema() -> dict[str, Any]:
    return _with_dialect(HttpDefaultsFile.model_json_schema())


def federal_sources_schema() -> dict[str, Any]:
    return _with_dialect(FederalSourcesFile.model_json_schema())


def cities_schema() -> dict[str, Any]:
    return _with_dialect(CitiesFile.model_json_schema())


def dim_data_sources_schema() -> dict[str, Any]:
    schema = TypeAdapter(DimDataSource).json_schema()
    schema["title"] = "dim_data_sources row"
    return _with_dialect(schema)


def property_transactions_schema() -> dict[str, Any]:
    schema = PropertyTransactionV1.model_json_schema(by_alias=True)
    schema["title"] = "property_transactions v1 event"
    schema["if"] = {
        "required": ["_data_origin"],
        "properties": {"_data_origin": {"const": "chaos_injected"}},
    }
    schema["then"] = {
        "required": ["_chaos_mode"],
        "properties": {"_chaos_mode": {"type": "string"}},
    }
    schema["else"] = {"properties": {"_chaos_mode": {"type": "null"}}}
    return _with_dialect(schema)


def _with_dialect(schema: dict[str, Any]) -> dict[str, Any]:
    return {"$schema": SCHEMA_DIALECT, **schema}


def _write_schema(path: Path, schema: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(schema, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def write_schemas(contracts_dir: Path = CONTRACTS_DIR) -> None:
    contracts_dir.mkdir(parents=True, exist_ok=True)
    _write_schema(contracts_dir / "http_defaults.schema.json", http_defaults_schema())
    _write_schema(
        contracts_dir / "federal_sources.schema.json",
        federal_sources_schema(),
    )
    _write_schema(contracts_dir / "cities.schema.json", cities_schema())
    _write_schema(
        contracts_dir / "dim_data_sources.schema.json",
        dim_data_sources_schema(),
    )
    _write_schema(
        contracts_dir / "property_transactions.schema.json",
        property_transactions_schema(),
    )


def main() -> None:
    write_schemas()


if __name__ == "__main__":
    main()
