"""Guard the transactions-consumer boundary: direct Iceberg writes only, no dlt/S3 clients."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Final

REPO_ROOT: Final = Path(__file__).resolve().parents[2]
SRC_ROOT: Final = REPO_ROOT / "src"
PACKAGE_ROOT: Final = SRC_ROOT / "canadian_buildings" / "ingest" / "transactions"

FORBIDDEN_MODULES: Final = frozenset(
    {
        "dlt",
        "canadian_buildings.ingest.iceberg_destination",
        "canadian_buildings.ingest.landing",
    }
)
FORBIDDEN_NAMES: Final = frozenset(
    {
        "get_s3_client",
        "get_duckdb_connection",
        "landing_rw",
        "serving_rw",
    }
)


def _modules() -> list[Path]:
    return sorted(PACKAGE_ROOT.rglob("*.py"))


def _module_parts(path: Path) -> tuple[str, ...]:
    parts = list(path.relative_to(SRC_ROOT).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return tuple(parts)


def _package_parts(path: Path) -> tuple[str, ...]:
    parts = _module_parts(path)
    return parts if path.name == "__init__.py" else parts[:-1]


def _resolve_import_from(path: Path, node: ast.ImportFrom) -> str | None:
    if node.level == 0:
        return node.module
    package = _package_parts(path)
    if node.level > len(package):
        return None
    base = package[: len(package) - (node.level - 1)]
    if node.module:
        return ".".join((*base, node.module))
    return ".".join(base)


def _is_forbidden_module(name: str) -> bool:
    return any(name == module or name.startswith(f"{module}.") for module in FORBIDDEN_MODULES)


def test_transactions_consumer_does_not_import_dlt_or_source_write_paths() -> None:
    violations: list[str] = []
    for path in _modules():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if _is_forbidden_module(alias.name):
                        violations.append(f"{path.name}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                resolved = _resolve_import_from(path, node)
                if resolved is not None and _is_forbidden_module(resolved):
                    violations.append(f"{path.name}:{node.lineno}: from {resolved} import ...")
                for alias in node.names:
                    target = f"{resolved}.{alias.name}" if resolved else alias.name
                    if _is_forbidden_module(target):
                        violations.append(f"{path.name}:{node.lineno}: import {target}")
    assert not violations, "\n".join(violations)


def test_transactions_consumer_does_not_reference_landing_or_serving_roles() -> None:
    violations: list[str] = []
    for path in _modules():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
                violations.append(f"{path.name}:{node.lineno}: name {node.id}")
            elif isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_NAMES:
                violations.append(f"{path.name}:{node.lineno}: attribute {node.attr}")
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node.value in FORBIDDEN_NAMES
            ):
                violations.append(f"{path.name}:{node.lineno}: literal {node.value!r}")
    assert not violations, "\n".join(violations)
