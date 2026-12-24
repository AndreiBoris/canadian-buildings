"""Typed failures and diagnostic redaction for the transactions consumer.

Every message produced here is credential-free and PII-free: catalog, S3, and
broker errors pass through :func:`sanitized_error`, which removes scoped keys
and the current batch's known PII values before the message reaches stderr,
logs, or the JSON summary.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Final

from canadian_buildings.config.transactions import PropertyTransactionV1
from canadian_buildings.contracts.dlq import PropertyTransactionDlqV1
from canadian_buildings.contracts.gateway import RawEvent
from canadian_buildings.lakehouse.redaction import redact_secrets
from canadian_buildings.lakehouse.settings import LakehouseSettings

REDACTED: Final = "***"
PII_KEYS: Final = frozenset({"owner_id", "name", "email"})
TRIVIAL_PAYLOADS: Final = frozenset({"null", "true", "false", "{}", "[]"})
MIN_REDACTABLE_LENGTH: Final = 3


class TransactionIngestError(RuntimeError):
    """A transactions-consumer runtime failure whose message is safe to print."""


class TransactionInputError(ValueError):
    """A missing, unreadable, or malformed input file (CLI exit ``2``)."""


def redact_pii(message: str, values: Iterable[str]) -> str:
    """Replace known PII values in ``message`` with ``***``.

    Empty, whitespace-only, and 1-2 character values are ignored so a tombstone
    (``raw_payload="null"``) or an empty message cannot mangle ordinary error
    text. Values are replaced longest-first so one value cannot partially
    consume another.
    """
    candidates = {
        value
        for value in values
        if isinstance(value, str) and value.strip() and len(value) >= MIN_REDACTABLE_LENGTH
    }
    for value in sorted(candidates, key=len, reverse=True):
        message = message.replace(value, REDACTED)
    return message


def collect_pii_values(
    raw_events: Sequence[RawEvent | None],
    pass_rows: Sequence[PropertyTransactionV1],
    dlq_rows: Sequence[PropertyTransactionDlqV1],
) -> tuple[str, ...]:
    """Return the PII values that a failed batch's error text must not expose.

    Valid records contribute their typed PII fields. DLQ records and raw events
    contribute the original payload text and any parseable ``owner_id`` /
    ``name`` / ``email`` values. Trivial JSON literals and 1-2 character tokens
    are skipped so a tombstone does not redact ordinary words from diagnostics.
    """
    values: set[str] = set()
    for row in pass_rows:
        values.add(row.owner_id)
        for party in (*row.grantors, *row.grantees):
            values.add(party.name)
        for grantee in row.grantees:
            values.add(grantee.email)
    for row in dlq_rows:
        _add_payload(values, row.raw_payload)
    for event in raw_events:
        if isinstance(event, Mapping):
            _collect_from_object(values, event)
        elif isinstance(event, bytes):
            _add_payload(values, event.decode("utf-8", errors="backslashreplace"))
        elif isinstance(event, str):
            _add_payload(values, event)
    return tuple(
        sorted((value for value in values if _is_redactable(value)), key=len, reverse=True)
    )


def sanitized_error(
    context: str,
    exc: BaseException,
    settings: LakehouseSettings,
    *,
    pii_values: Iterable[str] = (),
) -> TransactionIngestError:
    """Build a credential-free and PII-free runtime error.

    Callers must raise the returned error outside the ``except`` block so the
    original exception is not retained as ``__context__``.
    """
    detail = redact_secrets(redact_pii(str(exc), pii_values).strip(), settings)
    message = f"{context}: {type(exc).__name__}"
    if detail:
        message = f"{message}: {detail}"
    return TransactionIngestError(message)


def _is_redactable(value: str) -> bool:
    return (
        bool(value.strip())
        and len(value) >= MIN_REDACTABLE_LENGTH
        and value not in TRIVIAL_PAYLOADS
    )


def _add_payload(values: set[str], payload: str) -> None:
    if not _is_redactable(payload):
        return
    values.add(payload)
    try:
        parsed = json.loads(payload)
    except json.JSONDecodeError, ValueError:
        return
    _collect_from_object(values, parsed)


def _collect_from_object(values: set[str], value: object) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key in PII_KEYS and isinstance(item, str) and _is_redactable(item):
                values.add(item)
            else:
                _collect_from_object(values, item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_from_object(values, item)
