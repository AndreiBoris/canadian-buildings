"""Sanitized producer failures mapped to CLI exit codes.

The producer CLI catches only :class:`ProducerError` and :class:`OSError` so an
unexpected bug surfaces as a traceback instead of masquerading as a usage error.
"""

from __future__ import annotations


class ProducerError(RuntimeError):
    """Base class for expected, PII-free producer failures."""

    exit_code: int = 1


class UsageError(ProducerError):
    """Invalid CLI input or unrepresentable backfill data; exit ``2``."""

    exit_code = 2


class BackfillError(UsageError):
    """Backfill records cannot be represented as a typed Parquet table."""


class OutputError(ProducerError):
    """The backfill output path could not be written atomically."""


class DeliveryError(ProducerError):
    """Kafka delivery failed or the producer could not be constructed."""
