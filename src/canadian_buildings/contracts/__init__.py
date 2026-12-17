"""Reusable contract gateway, DLQ envelope, and PII property extraction."""

from .dlq import (
    CONTRACT_VERSION,
    ContractVersion,
    DlqErrorDetail,
    DlqErrorType,
    PropertyTransactionDlqV1,
    format_dlq_envelope,
)
from .gateway import GatewayContext, RawEvent, validate_property_transaction
from .pii import (
    PII_PROPERTY_PREFIX,
    PII_PROPERTY_VALUE,
    PII_SCHEMA_KEY,
    extract_pii_paths,
    pii_table_properties,
)

__all__ = [
    "CONTRACT_VERSION",
    "PII_PROPERTY_PREFIX",
    "PII_PROPERTY_VALUE",
    "PII_SCHEMA_KEY",
    "ContractVersion",
    "DlqErrorDetail",
    "DlqErrorType",
    "GatewayContext",
    "PropertyTransactionDlqV1",
    "RawEvent",
    "extract_pii_paths",
    "format_dlq_envelope",
    "pii_table_properties",
    "validate_property_transaction",
]
