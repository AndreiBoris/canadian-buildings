"""Enforce the directed first-party import graph.

Ruff's ``TID251`` is reserved for global API bans (``pytest.skip`` and the
``pytest.mark.skip*`` markers) and has no per-file exemptions, so those bans
apply in every first-party directory. The package graph is enforced here with
the standard-library ``ast`` parser, so the rules live in one declarative table
that scales as new top-level packages appear.

Layers (longest matching path prefix wins; a layer may always import itself):

* ``src/canadian_buildings`` -- runtime leaf; imports no other layer.
* ``infra`` -- admin tooling; may import the runtime package.
* ``producer`` -- isolated synthetic-data boundary; imports only itself.
* ``tests`` -- may import the runtime package.
* ``tests/infra`` -- may also import ``infra``.

Deleting this test re-opens the graph: Ruff no longer bans ``infra`` or
``producer`` imports, so ``make verify`` would pass with a forbidden import.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import Final

REPO_ROOT: Final = Path(__file__).resolve().parents[2]

# Importing layer -> first-party modules it may import (itself is implicit).
ALLOWED_IMPORTS: Final[dict[str, frozenset[str]]] = {
    "src/canadian_buildings": frozenset(),
    "infra": frozenset({"canadian_buildings"}),
    "producer": frozenset(),
    "tests": frozenset({"canadian_buildings"}),
    "tests/infra": frozenset({"canadian_buildings", "infra"}),
}

FIRST_PARTY: Final = frozenset({"canadian_buildings", "infra", "producer", "tests"})


def _own_module(layer: str) -> str:
    """Return the importable module a layer lives in."""
    parts = layer.split("/")
    return parts[1] if parts[0] == "src" else parts[0]


def _python_files() -> Iterator[Path]:
    seen: set[Path] = set()
    for layer in ALLOWED_IMPORTS:
        for path in (REPO_ROOT / layer).rglob("*.py"):
            if "__pycache__" in path.parts or path in seen:
                continue
            seen.add(path)
            yield path


def _layer_for(relative: Path) -> str:
    matches = [layer for layer in ALLOWED_IMPORTS if relative.as_posix().startswith(f"{layer}/")]
    assert matches, f"{relative} is not covered by an import boundary"
    return max(matches, key=len)


def _first_party_imports(tree: ast.AST) -> Iterator[tuple[str, int]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".")[0], node.lineno
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module.split(".")[0], node.lineno


def test_first_party_imports_follow_the_declared_graph() -> None:
    violations: list[str] = []
    for path in _python_files():
        relative = path.relative_to(REPO_ROOT)
        layer = _layer_for(relative)
        allowed = ALLOWED_IMPORTS[layer] | {_own_module(layer)}
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(relative))
        for module, lineno in _first_party_imports(tree):
            if module in FIRST_PARTY and module not in allowed:
                violations.append(f"{relative}:{lineno}: {layer} must not import {module}")
    assert not violations, "import boundary violations:\n" + "\n".join(violations)


def test_every_first_party_package_has_a_boundary() -> None:
    discovered = {
        path.name
        for parent in (REPO_ROOT, REPO_ROOT / "src")
        for path in parent.iterdir()
        if path.is_dir() and (path / "__init__.py").is_file()
    }
    declared = {_own_module(layer) for layer in ALLOWED_IMPORTS}
    missing = discovered - declared
    assert not missing, f"declare an import boundary for: {sorted(missing)}"
