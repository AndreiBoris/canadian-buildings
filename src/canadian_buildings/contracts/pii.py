"""Derive canonical Iceberg PII properties from the JSON Schema contract."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any, Final

from canadian_buildings.config.transactions import PropertyTransactionV1

PII_SCHEMA_KEY: Final = "x-pii"
PII_PROPERTY_PREFIX: Final = "pii."
PII_PROPERTY_VALUE: Final = "true"

_MISSING: Final = object()


def extract_pii_paths(
    schema: Mapping[str, Any] | None = None,
) -> tuple[str, ...]:
    """Return sorted, dotted Iceberg column paths tagged ``x-pii: true``.

    Array steps collapse to their parent field name: JSON Schema
    ``grantees[].email`` becomes Iceberg column ``grantees.email``. A malformed
    annotation, an external ``$ref``, or a recursive ``$ref`` fails closed
    rather than silently omitting a PII path.
    """
    root = PropertyTransactionV1.model_json_schema(by_alias=True) if schema is None else schema
    return tuple(sorted(set(_walk(root, root, (), frozenset()))))


def pii_table_properties(
    schema: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """Return the canonical ``pii.<column> = "true"`` Iceberg property map."""
    return {
        f"{PII_PROPERTY_PREFIX}{path}": PII_PROPERTY_VALUE for path in extract_pii_paths(schema)
    }


def _walk(
    node: Any,
    root: Mapping[str, Any],
    path: tuple[str, ...],
    ref_stack: frozenset[str],
) -> Iterator[str]:
    if not isinstance(node, Mapping):
        return

    if "$ref" in node:
        ref = node["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/$defs/"):
            raise ValueError(f"unsupported $ref in PII schema: {ref!r}")
        name = ref.removeprefix("#/$defs/")
        if name in ref_stack:
            raise ValueError(f"recursive $ref in PII schema: {name}")
        defs = root.get("$defs")
        if not isinstance(defs, Mapping) or name not in defs:
            raise ValueError(f"unresolved $ref in PII schema: {ref!r}")
        yield from _walk(defs[name], root, path, ref_stack | {name})

        siblings = {key: value for key, value in node.items() if key != "$ref"}
        if siblings:
            yield from _walk(siblings, root, path, ref_stack)
        return

    pii = node.get(PII_SCHEMA_KEY, _MISSING)
    if pii is not _MISSING and pii is not True:
        raise ValueError(f"{PII_SCHEMA_KEY} must be true at {'.'.join(path) or '<root>'}")
    if pii is True:
        if not path:
            raise ValueError(f"{PII_SCHEMA_KEY} cannot annotate the schema root")
        yield ".".join(path)

    properties = node.get("properties")
    if isinstance(properties, Mapping):
        for name in sorted(properties):
            yield from _walk(properties[name], root, (*path, str(name)), ref_stack)

    items = node.get("items")
    if isinstance(items, Mapping):
        yield from _walk(items, root, path, ref_stack)

    for keyword in ("anyOf", "oneOf", "allOf"):
        variants = node.get(keyword)
        if isinstance(variants, list):
            for variant in variants:
                yield from _walk(variant, root, path, ref_stack)
