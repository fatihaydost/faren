"""Spec-version-scoped probation fingerprinting and readiness guards (C3, C5, R5)."""

from __future__ import annotations

import hashlib
import json
import math
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from faren.radar.models import GraduationState
from faren.records.models import KEY_SEPARATOR, RecordSchema

ProbationOutcome = Literal[
    "verified",
    "unchanged_skipped",
    "inconclusive",
    "failed",
]


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    return value


def _reject_bool_and_non_finite(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Boolean value is not allowed for numeric field")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Numeric field must be finite")
    return value


class SourceNotReadyError(Exception):
    """Raised when a source's graduation_state forbids the requested run or replay (C2, C5)."""

    def __init__(
        self,
        source_id: str,
        graduation_state: GraduationState,
        message: str | None = None,
    ) -> None:
        self.source_id = source_id
        self.graduation_state = graduation_state
        super().__init__(
            message or f"Source {source_id!r} is in {graduation_state!r} state and cannot be run"
        )


class SnapshotNotFoundError(Exception):
    """Raised when a snapshot bundle is missing, not owned by the source, or corrupt (C2)."""

    def __init__(
        self,
        source_id: str,
        bundle_id: str,
        message: str | None = None,
    ) -> None:
        self.source_id = source_id
        self.bundle_id = bundle_id
        super().__init__(
            message or f"Snapshot bundle {bundle_id!r} not found for source {source_id!r}"
        )


class ReplayVerificationResult(BaseModel):
    """Verification-only deterministic replay outcome without mutating run/record history (C2)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    bundle_id: str = Field(..., min_length=1)
    spec_version: int = Field(..., ge=1)
    outcome: ProbationOutcome
    probation_verified_runs: int = Field(..., ge=0)
    probation_required_runs: int = Field(..., ge=1)
    graduation_state: GraduationState
    overlap_score: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    grounded_canary_count: int = Field(default=0, ge=0)
    llm_calls: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    detail: str = ""

    @field_validator("source_id", "bundle_id")
    @classmethod
    def _validate_required_ids(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "identifier")

    @field_validator(
        "spec_version",
        "probation_verified_runs",
        "probation_required_runs",
        "overlap_score",
        "grounded_canary_count",
        "llm_calls",
        "total_tokens",
        mode="before",
    )
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


def _canonicalize_string(value: str) -> str:
    """Normalize text with Unicode NFC + trim + internal whitespace collapse (case-preserving)."""
    return " ".join(unicodedata.normalize("NFC", value).strip().split())


def _canonicalize_record_key(record_key: str) -> str:
    """Canonicalize a record key while preserving composite ``KEY_SEPARATOR`` (``\\x1f``) parts."""
    if not isinstance(record_key, str) or not record_key.strip():
        raise ValueError("record_key must be a non-empty, non-whitespace string")
    raw_parts = record_key.split(KEY_SEPARATOR)
    canonical_parts: list[str] = []
    for part in raw_parts:
        normalized = _canonicalize_string(part)
        if not normalized:
            raise ValueError(f"record_key {record_key!r} contains an empty key segment")
        canonical_parts.append(normalized)
    return KEY_SEPARATOR.join(canonical_parts)


def _canonicalize_fingerprint_value(value: Any) -> Any:
    """Canonicalize a single field value into a deterministic JSON-serializable primitive."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Non-finite float value is not allowed in fingerprint: {value!r}")
        return 0.0 if value == 0.0 else value
    if isinstance(value, str):
        return _canonicalize_string(value)
    if isinstance(value, (list, tuple)):
        return [_canonicalize_fingerprint_value(item) for item in value]
    if isinstance(value, Mapping):
        return {
            str(k): _canonicalize_fingerprint_value(v)
            for k, v in sorted(value.items(), key=lambda entry: str(entry[0]))
        }
    raise TypeError(f"Unsupported value type {type(value).__name__} for probation fingerprint")


def select_probation_fingerprint_fields(schema: RecordSchema) -> tuple[str, ...]:
    """Return sorted schema field names hashed for distinct-record-set probation (C3, R5).

    Includes strictly ``track_changes == True`` schema fields so volatile untracked fields
    (such as view counts or relative timestamps) never trigger spurious Canary LLM calls.
    Falls back to all declared schema fields when zero fields have ``track_changes == True``.
    """
    if not isinstance(schema, RecordSchema):
        raise TypeError(f"Expected RecordSchema, got {type(schema).__name__}")
    tracked = tuple(sorted(field.name for field in schema.fields if field.track_changes))
    if tracked:
        return tracked
    return tuple(sorted(field.name for field in schema.fields))


def compute_record_set_fingerprint(
    validated_records: Sequence[tuple[str, Mapping[str, Any]]],
    schema: RecordSchema,
) -> str:
    """Compute a canonical SHA-256 hex digest over sorted ``(record_key, tracked_fields)`` (C3).

    Guarantees:
    - Independent of DOM card order (entries sorted by canonical ``record_key``).
    - Independent of raw HTML churn, timestamps, and ``track_changes == False`` volatile fields.
    - Deterministic across Unicode NFC/NFD forms, redundant whitespace, and ``-0.0`` vs ``0.0``.
    - Preserves composite ``KEY_SEPARATOR`` (``\\x1f``) boundaries and case sensitivity.
    """
    fingerprint_fields = select_probation_fingerprint_fields(schema)
    fields_by_name = schema.field_map()

    canonical_by_key: dict[str, dict[str, Any]] = {}
    for record_key, record_data in validated_records:
        canonical_key = _canonicalize_record_key(record_key)
        if not isinstance(record_data, Mapping):
            raise TypeError(
                f"Record payload for {record_key!r} must be a mapping, "
                f"got {type(record_data).__name__}"
            )
        if canonical_key in canonical_by_key:
            raise ValueError(f"Duplicate record_key {canonical_key!r} in validated_records")

        tracked_fields: dict[str, Any] = {}
        for field_name in fingerprint_fields:
            raw_value = record_data.get(field_name)
            field_def = fields_by_name[field_name]
            if (
                field_def.type == "float"
                and isinstance(raw_value, int)
                and not isinstance(raw_value, bool)
            ):
                raw_value = float(raw_value)
            tracked_fields[field_name] = _canonicalize_fingerprint_value(raw_value)
        canonical_by_key[canonical_key] = tracked_fields

    entries: list[list[Any]] = [[key, canonical_by_key[key]] for key in sorted(canonical_by_key)]
    canonical_json = json.dumps(
        entries,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


__all__ = [
    "ProbationOutcome",
    "ReplayVerificationResult",
    "SnapshotNotFoundError",
    "SourceNotReadyError",
    "compute_record_set_fingerprint",
    "select_probation_fingerprint_fields",
]
