"""Typed failures for the shared source ingest runtime.

Messages on these exceptions are credential-free by construction: every raise
site passes the underlying text through ``redact_secrets`` and uses
``from None`` so a traceback cannot re-expose the original error.
"""

from __future__ import annotations


class IngestError(RuntimeError):
    """Base class for source ingest failures that are safe to print."""


class IngestConfigError(IngestError):
    """A required runtime setting is missing, invalid, or unsafe."""


class OfflineModeError(IngestError):
    """An offline run attempted to reach an upstream HTTP endpoint."""


class EnvelopeCollisionError(IngestError):
    """An upstream row already carries a reserved source ingest envelope column."""


class HttpError(IngestError):
    """An upstream HTTP request failed after the configured retry budget."""


class LandingCacheError(IngestError):
    """A landing-bucket operation failed; the message is credential-free."""


class SourceFormatError(IngestError):
    """An upstream archive or geometry does not match the configured format.

    Raised instead of guessing: a wrong archive member, a mismatched CRS, or an
    unreadable geometry must fail that source rather than silently load rows
    with shifted columns or invented geometry.
    """


class DestinationError(RuntimeError):
    """A raw-Iceberg write failed; the message is credential-free.

    Deliberately not an ``IngestError``: dlt's retry loop must treat it as an
    ordinary load failure, while the CLI must not mistake it for bad config.
    """
