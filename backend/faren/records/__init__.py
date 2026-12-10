"""Record schema, canonical key normalization, R3/C1 validation, diff engine, and quarantine."""

from faren.records.diff import DiffOutcome, compute_record_diff
from faren.records.models import (
    DISALLOWED_KEY_FIELD_TYPES,
    KEY_SEPARATOR,
    MAX_FIELD_LABEL_LENGTH,
    Expectations,
    FieldDef,
    FieldType,
    Record,
    RecordSchema,
    RecordStatus,
    build_canonical_record_key,
    is_valid_http_url,
    normalize_key_value,
    schemas_match_for_lock,
    validate_record_batch,
)
from faren.records.quarantine import (
    KEY_DRIFT_MATCH_THRESHOLD,
    MIN_PRIOR_RECORDS_FOR_CHURN_GUARD,
    AnomalyDecision,
    AnomalyKind,
    evaluate_run_anomaly,
    select_fingerprint_fields,
)

__all__ = [
    "DISALLOWED_KEY_FIELD_TYPES",
    "KEY_DRIFT_MATCH_THRESHOLD",
    "KEY_SEPARATOR",
    "MAX_FIELD_LABEL_LENGTH",
    "MIN_PRIOR_RECORDS_FOR_CHURN_GUARD",
    "AnomalyDecision",
    "AnomalyKind",
    "DiffOutcome",
    "Expectations",
    "FieldDef",
    "FieldType",
    "Record",
    "RecordSchema",
    "RecordStatus",
    "build_canonical_record_key",
    "compute_record_diff",
    "evaluate_run_anomaly",
    "is_valid_http_url",
    "normalize_key_value",
    "schemas_match_for_lock",
    "select_fingerprint_fields",
    "validate_record_batch",
]
