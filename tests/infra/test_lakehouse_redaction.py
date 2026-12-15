"""Unit tests for the shared lakehouse secret redactor."""

from __future__ import annotations

import pytest

from canadian_buildings.lakehouse.redaction import REDACTED, redact_secrets
from canadian_buildings.lakehouse.settings import (
    RUNTIME_ROLES,
    LakehouseSettings,
    ScopedKey,
)


def _settings() -> LakehouseSettings:
    keys = {
        role: ScopedKey(
            access_key_id=f"GK{index:024x}",
            secret_access_key=f"{role}-secret",
        )
        for index, role in enumerate(RUNTIME_ROLES, start=1)
    }
    return LakehouseSettings(
        landing_rw=keys["landing_rw"],
        warehouse_rw=keys["warehouse_rw"],
        serving_rw=keys["serving_rw"],
    )


def test_redacts_every_runtime_access_key_and_secret() -> None:
    settings = _settings()
    values = [
        value
        for role in RUNTIME_ROLES
        for value in (
            settings.scoped_key(role).access_key_id,
            settings.scoped_key(role).secret_access_key.get_secret_value(),
        )
    ]

    redacted = redact_secrets(" | ".join(values), settings)

    assert redacted == " | ".join([REDACTED] * len(values))
    assert all(value not in redacted for value in values)


def test_redacts_extra_secrets_and_sql_escaped_forms() -> None:
    key = ScopedKey(access_key_id="GK'quoted", secret_access_key="sec'ret")
    settings = LakehouseSettings(landing_rw=key, warehouse_rw=key, serving_rw=key)
    extras = ("admin-token'value", "ab'", "ephemeral'secret")
    message = (
        "raw GK'quoted sec'ret admin-token'value ab' ephemeral'secret "
        "escaped GK''quoted sec''ret admin-token''value ab'' ephemeral''secret"
    )

    redacted = redact_secrets(message, settings, extra_secrets=extras)

    assert redacted == "raw *** *** *** *** *** escaped *** *** *** *** ***"
    assert "'" not in redacted


def test_keeps_ephemeral_access_key_id_visible() -> None:
    settings = _settings()
    access_key_id = f"GK{'f' * 24}"
    ephemeral_secret = "ephemeral-secret-value"
    message = (
        f"failed to delete bootstrap_lifecycle key(s): ['{access_key_id}'] after {ephemeral_secret}"
    )

    redacted = redact_secrets(message, settings, extra_secrets=(ephemeral_secret,))

    assert access_key_id in redacted
    assert ephemeral_secret not in redacted


def test_ignores_empty_extra_secrets() -> None:
    assert redact_secrets("plain message", _settings(), extra_secrets=("",)) == ("plain message")


def test_rejects_a_bare_string_extra_secrets() -> None:
    with pytest.raises(TypeError, match="extra_secrets"):
        redact_secrets("message", _settings(), extra_secrets="secret")
