"""Resolve and parse the shared local environment file.

Read order outside the sandbox is ``CANADIAN_BUILDINGS_ENV_FILE``, then a
repo-local ``.env``, then ``${XDG_CONFIG_HOME:-~/.config}/canadian-buildings/.env``.
The write path deliberately skips the repo-local file so secret generation never
lands inside a worktree by accident.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

ENV_FILE_ENV: Final = "CANADIAN_BUILDINGS_ENV_FILE"
APP_CONFIG_DIR: Final = "canadian-buildings"
ENV_FILENAME: Final = ".env"
REPO_ROOT: Final = Path(__file__).resolve().parents[2]

# Temporary harness seam: the sandbox is slated for extraction into its own
# repository. Keep the marker check here so settings code never learns about it.
SANDBOX_MARKER: Final = Path("/etc/opencode/sandbox")

_ENV_LINE_RE: Final = re.compile(
    r"^(?P<prefix>\s*(?:export\s+)?)(?P<key>[A-Za-z_][A-Za-z0-9_]*)"
    r"(?P<sep>\s*=\s*)(?P<value>.*)$"
)


@dataclass(frozen=True)
class EnvLine:
    """One parsed ``KEY=value`` line."""

    prefix: str
    key: str
    value: str


def _unquote(value: str) -> str:
    """Strip matching quotes and a trailing comment from a raw env value.

    Symmetric with ``infra.env_gen._format_value``: a double-quoted value may
    escape an embedded ``"`` as ``\\"``. An unterminated quote is left as-is.
    """
    value = value.strip()
    if value.startswith(("'", '"')):
        quote = value[0]
        unescaped: list[str] = []
        index = 1
        while index < len(value):
            character = value[index]
            if (
                quote == '"'
                and character == "\\"
                and index + 1 < len(value)
                and value[index + 1] == '"'
            ):
                unescaped.append('"')
                index += 2
                continue
            if character == quote:
                return "".join(unescaped)
            unescaped.append(character)
            index += 1
    if " #" in value:
        value = value.split(" #", 1)[0].rstrip()
    return value


def parse_env_line(line: str) -> EnvLine | None:
    """Return the key and unquoted value from one env-file line, if any."""
    match = _ENV_LINE_RE.match(line)
    if match is None:
        return None
    return EnvLine(
        prefix=match["prefix"],
        key=match["key"],
        value=_unquote(match["value"]),
    )


def parse_env_text(text: str) -> dict[str, str]:
    """Parse a whole env file, ignoring comments and malformed lines."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        parsed = parse_env_line(line)
        if parsed is not None:
            values[parsed.key] = parsed.value
    return values


def read_env_file(path: Path) -> dict[str, str]:
    """Read ``path`` if it is a file; otherwise return an empty mapping."""
    if not path.is_file():
        return {}
    return parse_env_text(path.read_text(encoding="utf-8"))


def is_sandbox() -> bool:
    """Return whether the current process runs in the local sbx harness."""
    return SANDBOX_MARKER.is_file()


def sandbox_dummy_value(name: str) -> str:
    """Return a deterministic, format-valid dummy credential for ``name``."""
    digest = hashlib.sha256(f"sandbox:{name}".encode()).hexdigest()
    if name.endswith("_ACCESS_KEY_ID"):
        return f"GK{digest[:24]}"
    if name.endswith("_SECRET_ACCESS_KEY") or name.endswith("_RPC_SECRET"):
        return digest
    return f"proxy-managed-{digest[:24]}"


def _xdg_env_file(environ: Mapping[str, str]) -> Path:
    xdg_config_home = environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg_config_home).expanduser() if xdg_config_home else Path.home() / ".config"
    return base / APP_CONFIG_DIR / ENV_FILENAME


def default_env_file(
    environ: Mapping[str, str] | None = None,
    *,
    repo_root: Path | None = None,
) -> Path:
    """Resolve the env file used for reads."""
    env = os.environ if environ is None else environ
    override = env.get(ENV_FILE_ENV, "").strip()
    if override:
        return Path(override).expanduser()

    root = REPO_ROOT if repo_root is None else repo_root
    repo_env = root / ENV_FILENAME
    if repo_env.is_file():
        return repo_env
    return _xdg_env_file(env)


def default_write_env_file(environ: Mapping[str, str] | None = None) -> Path:
    """Resolve the env file used for writes.

    Unlike :func:`default_env_file`, this never selects a repo-local ``.env``
    implicitly. Writing secrets into a worktree makes ``make secrets`` fail and
    exposes them to the sandbox; callers must pass an explicit path to do that.
    """
    env = os.environ if environ is None else environ
    override = env.get(ENV_FILE_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    return _xdg_env_file(env)


def _merge_env_file(env: dict[str, str], path: Path) -> None:
    for key, value in read_env_file(path).items():
        env.setdefault(key, value)


def resolve_environ(
    environ: Mapping[str, str] | None = None,
    *,
    env_file: str | Path | None = None,
    repo_root: Path | None = None,
    sandbox_defaults: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Resolve settings values from an explicit mapping or the env-file hierarchy.

    Explicit ``environ`` and ``env_file`` inputs always win. Sandbox dummy
    defaults fill gaps in the process environment during implicit loading, so
    the same explicit test file works identically inside and outside the sandbox.
    """
    if environ is not None:
        env = dict(environ)
        if env_file is not None:
            _merge_env_file(env, Path(env_file).expanduser())
        return env

    env = dict(os.environ)
    explicit: str | Path | None = env_file
    if explicit is None:
        override = env.get(ENV_FILE_ENV, "").strip()
        if override:
            explicit = override

    if explicit is not None:
        _merge_env_file(env, Path(explicit).expanduser())
        return env

    if is_sandbox():
        for name, value in (sandbox_defaults or {}).items():
            env.setdefault(name, value)
        return env

    _merge_env_file(env, default_env_file(env, repo_root=repo_root))
    return env
