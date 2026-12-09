"""Merge-only generator for local infrastructure secrets."""

from __future__ import annotations

import argparse
import os
import secrets
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from canadian_buildings.env_file import (
    REPO_ROOT,
    default_write_env_file,
    parse_env_line,
    parse_env_text,
)
from canadian_buildings.lakehouse.settings import (
    ENV_LANDING_RW_ACCESS_KEY_ID,
    ENV_LANDING_RW_SECRET_ACCESS_KEY,
    ENV_SERVING_RW_ACCESS_KEY_ID,
    ENV_SERVING_RW_SECRET_ACCESS_KEY,
    ENV_WAREHOUSE_RW_ACCESS_KEY_ID,
    ENV_WAREHOUSE_RW_SECRET_ACCESS_KEY,
)
from infra.settings import (
    ENV_DAGSTER_DB,
    ENV_GARAGE_ADMIN_TOKEN,
    ENV_GARAGE_RPC_SECRET,
    ENV_LAKEKEEPER_DB,
    ENV_LAKEKEEPER_PG_ENCRYPTION,
    ENV_MARQUEZ_DB,
    ENV_POSTGRES_SUPERUSER,
)

TEMPLATE_PATH: Final = Path(__file__).resolve().parents[1] / ".env.example"
PLACEHOLDER_VALUES: Final = frozenset(
    {"", "changeme", "change-me", "replace-me", "placeholder", "__generate__"}
)


@dataclass(frozen=True)
class ManagedKey:
    """One generated secret key and its value generator."""

    name: str
    generate: Callable[[], str]


@dataclass(frozen=True)
class EnvGenResult:
    """Summary of one merge-only env generation run."""

    path: Path
    generated: int
    preserved: int
    added: int


def _garage_access_key_id() -> str:
    return f"GK{secrets.token_hex(12)}"


def _hex64() -> str:
    return secrets.token_hex(32)


def _passphrase() -> str:
    return secrets.token_urlsafe(32)


MANAGED_KEYS: Final = (
    ManagedKey(ENV_LANDING_RW_ACCESS_KEY_ID, _garage_access_key_id),
    ManagedKey(ENV_LANDING_RW_SECRET_ACCESS_KEY, _hex64),
    ManagedKey(ENV_WAREHOUSE_RW_ACCESS_KEY_ID, _garage_access_key_id),
    ManagedKey(ENV_WAREHOUSE_RW_SECRET_ACCESS_KEY, _hex64),
    ManagedKey(ENV_SERVING_RW_ACCESS_KEY_ID, _garage_access_key_id),
    ManagedKey(ENV_SERVING_RW_SECRET_ACCESS_KEY, _hex64),
    ManagedKey(ENV_GARAGE_ADMIN_TOKEN, _passphrase),
    ManagedKey(ENV_GARAGE_RPC_SECRET, _hex64),
    ManagedKey(ENV_POSTGRES_SUPERUSER, _passphrase),
    ManagedKey(ENV_LAKEKEEPER_DB, _passphrase),
    ManagedKey(ENV_DAGSTER_DB, _passphrase),
    ManagedKey(ENV_MARQUEZ_DB, _passphrase),
    ManagedKey(ENV_LAKEKEEPER_PG_ENCRYPTION, _passphrase),
)


def _is_placeholder(value: str) -> bool:
    return value.strip().lower() in PLACEHOLDER_VALUES


def _format_value(value: str) -> str:
    if any(character.isspace() for character in value) or "#" in value:
        return '"' + value.replace('"', '\\"') + '"'
    return value


def _write_private(path: Path, text: str) -> None:
    """Write ``text`` atomically with owner-only file permissions.

    Only a parent directory created here is tightened to 0700; an existing
    parent is never chmod-ed, so ``--env-file /tmp/test.env`` cannot make
    ``/tmp`` owner-only. Keep that guard when refactoring.
    """
    parent = path.parent
    if not parent.exists():
        parent.mkdir(parents=True, mode=0o700)
        os.chmod(parent, 0o700)

    file_descriptor, temporary_name = tempfile.mkstemp(
        dir=parent,
        prefix=f".{path.name}.",
        text=True,
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.chmod(temporary_path, 0o600)
        os.replace(temporary_path, path)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def generate_env(
    target: Path,
    *,
    template: Path = TEMPLATE_PATH,
    force: bool = False,
) -> EnvGenResult:
    """Fill missing or placeholder managed keys, preserving everything else.

    Writes are atomic (0600 file; 0700 parent only when created here) and raise
    ``FileNotFoundError`` when ``template`` is missing.
    """
    target = target.expanduser()
    if not template.is_file():
        raise FileNotFoundError(f"template not found: {template}")

    template_text = template.read_text(encoding="utf-8")
    template_values = parse_env_text(template_text)
    target_text = target.read_text(encoding="utf-8") if target.is_file() else template_text
    target_values = parse_env_text(target_text)

    replacements: dict[str, str] = {}
    generated = 0
    preserved = 0
    for managed in MANAGED_KEYS:
        current = target_values.get(managed.name, "")
        if force or _is_placeholder(current):
            replacements[managed.name] = managed.generate()
            generated += 1
        else:
            preserved += 1

    lines = target_text.splitlines()
    for index, line in enumerate(lines):
        parsed = parse_env_line(line)
        if parsed is not None and parsed.key in replacements:
            lines[index] = f"{parsed.prefix}{parsed.key}={_format_value(replacements[parsed.key])}"

    seen = set(target_values)
    missing = [key for key in template_values if key not in seen]
    if missing:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("# Added by make infra-env")
        for key in missing:
            value = replacements.get(key, template_values[key])
            lines.append(f"{key}={_format_value(value)}")

    output = "\n".join(lines)
    if output:
        output += "\n"
    _write_private(target, output)

    return EnvGenResult(
        path=target,
        generated=generated,
        preserved=preserved,
        added=len(missing),
    )


def _warn_if_inside_repo(path: Path) -> None:
    resolved = path.expanduser().resolve()
    if resolved.is_relative_to(REPO_ROOT):
        print(
            "warning: target is inside the worktree; `make secrets` will scan it",
            file=sys.stderr,
        )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the merge-only env generator CLI.

    Returns 0 on success and 2 when the template (default ``.env.example``) is
    missing.
    """
    parser = argparse.ArgumentParser(
        description="Generate missing local infrastructure secrets (merge-only).",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Target env file (default: shared write resolver).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Rotate every managed secret, even when a value already exists.",
    )
    args = parser.parse_args(argv)

    target = args.env_file.expanduser() if args.env_file is not None else default_write_env_file()
    try:
        result = generate_env(target, force=args.force)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    _warn_if_inside_repo(result.path)
    print(
        f"infra-env: wrote {result.path} "
        f"({result.generated} generated, {result.preserved} preserved, "
        f"{result.added} added)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
