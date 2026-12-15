"""Redact runtime lakehouse credentials from diagnostic text.

Shared by the runtime clients and the host-side bootstraps. Admin credentials
arrive as raw ``extra_secrets`` strings, so this module never imports
``infra.settings``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

from .settings import RUNTIME_ROLES, LakehouseSettings

REDACTED: Final = "***"


def redact_secrets(
    message: str,
    settings: LakehouseSettings,
    *,
    extra_secrets: Iterable[str] = (),
) -> str:
    """Replace every runtime key/secret and ``extra_secrets`` with ``***``.

    Both raw and SQL-escaped (``'`` -> ``''``) forms are candidates, and the
    replacement runs longest-first so an escaped value cannot be partially
    replaced first and leave a stray quote. Empty values are ignored.
    """
    if isinstance(extra_secrets, str):
        raise TypeError("extra_secrets must be an iterable of secrets, not a string")

    raw_values: set[str] = set(extra_secrets)
    for role in RUNTIME_ROLES:
        key = settings.scoped_key(role)
        raw_values.add(key.access_key_id)
        raw_values.add(key.secret_access_key.get_secret_value())

    candidates: set[str] = set()
    for value in raw_values:
        if not value:
            continue
        candidates.add(value)
        candidates.add(value.replace("'", "''"))

    for value in sorted(candidates, key=len, reverse=True):
        message = message.replace(value, REDACTED)
    return message
