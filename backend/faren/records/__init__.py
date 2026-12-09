"""Record schema, canonical key normalization, R3/C1 validation, and deterministic diff engine."""

from faren.records.diff import DiffOutcome, compute_record_diff
from faren.records.models import (
    DISALLOWED_KEY_FIELD_TYPES,
    KEY_SEPARATOR,
    Expectations,
    FieldDef,
    FieldType,
    Record,
    RecordSchema,
    RecordStatus,
    build_canonical_record_key,
    is_valid_http_url,
    normalize_key_value,
    validate_record_batch,
)

__all__ = [
    "DISALLOWED_KEY_FIELD_TYPES",
    "KEY_SEPARATOR",
    "DiffOutcome",
    "Expectations",
    "FieldDef",
    "FieldType",
    "Record",
    "RecordSchema",
    "RecordStatus",
    "build_canonical_record_key",
    "compute_record_diff",
    "is_valid_http_url",
    "normalize_key_value",
    "validate_record_batch",
]
