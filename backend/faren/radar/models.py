"""Core radar change event, health metrics, and run result contracts."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

GraduationState = Literal["exploring", "probation", "scripted"]
HealthState = Literal[
    "healthy",
    "suspect",
    "confirmed_drift",
    "repairing",
    "probation",
    "needs_attention",
]
ChangeKind = Literal["new", "changed", "gone", "bulk_summary"]
RunStatus = Literal["ok", "fetch_error", "extract_error", "quarantined", "needs_attention"]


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


class ChangeEvent(BaseModel):
    """Structured record-level or bulk-summary change emitted by a source run."""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    run_id: str = Field(..., min_length=1)
    record_key: str | None = None
    kind: ChangeKind
    changed_fields: list[str] = Field(default_factory=list)
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    quarantined: bool = False
    created_at: datetime

    @field_validator("event_id", "source_id", "run_id")
    @classmethod
    def _validate_required_ids(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "identifier")

    @field_validator("record_key")
    @classmethod
    def _validate_record_key(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "record_key")
        return value

    @field_validator("changed_fields")
    @classmethod
    def _validate_changed_fields(cls, fields: list[str]) -> list[str]:
        seen: set[str] = set()
        for field_name in fields:
            _require_non_blank(field_name, "changed_fields item")
            if field_name in seen:
                raise ValueError(f"Duplicate field name {field_name!r} in changed_fields")
            seen.add(field_name)
        return fields

    @model_validator(mode="after")
    def _validate_kind_requirements(self) -> ChangeEvent:
        if self.kind == "changed" and not self.changed_fields:
            raise ValueError("ChangeEvent with kind='changed' requires non-empty changed_fields")
        if self.kind != "bulk_summary" and self.record_key is None:
            raise ValueError(f"ChangeEvent with kind={self.kind!r} requires a non-empty record_key")
        return self


class HealthMetrics(BaseModel):
    """Per-run source health metrics and orthogonal Graduation/Health states (spec §3.6)."""

    model_config = ConfigDict(extra="forbid")

    record_count: int = Field(..., ge=0)
    rolling_median: float | None = Field(default=None, ge=0.0, allow_inf_nan=False)
    key_overlap: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    required_fill_rate: float = Field(..., ge=0.0, le=1.0, allow_inf_nan=False)
    dom_fingerprint: str | None = None
    health_state: HealthState = "healthy"
    graduation_state: GraduationState = "exploring"

    @field_validator(
        "record_count",
        "rolling_median",
        "key_overlap",
        "required_fill_rate",
        mode="before",
    )
    @classmethod
    def _validate_numeric_inputs(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @field_validator("dom_fingerprint")
    @classmethod
    def _validate_dom_fingerprint(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "dom_fingerprint")
        return value


class RunResult(BaseModel):
    """Summary contract emitted at completion of a single source monitoring run."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    spec_version: int = Field(..., ge=1)
    status: RunStatus
    started_at: datetime
    finished_at: datetime
    duration_ms: float = Field(..., ge=0.0, allow_inf_nan=False)
    records_extracted: int = Field(default=0, ge=0)
    changes_detected: int = Field(default=0, ge=0)
    llm_calls: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    health_metrics: HealthMetrics | None = None
    error_message: str | None = None

    @field_validator(
        "spec_version",
        "duration_ms",
        "records_extracted",
        "changes_detected",
        "llm_calls",
        "total_tokens",
        mode="before",
    )
    @classmethod
    def _validate_numeric_inputs(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @field_validator("run_id", "source_id")
    @classmethod
    def _validate_required_ids(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "identifier")

    @field_validator("error_message")
    @classmethod
    def _validate_error_message(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "error_message")
        return value

    @model_validator(mode="after")
    def _validate_timestamps(self) -> RunResult:
        started_aware = (
            self.started_at.tzinfo is not None and self.started_at.utcoffset() is not None
        )
        finished_aware = (
            self.finished_at.tzinfo is not None and self.finished_at.utcoffset() is not None
        )
        if started_aware != finished_aware:
            raise ValueError(
                "started_at and finished_at must both be timezone-aware or both be naive"
            )
        if self.finished_at < self.started_at:
            raise ValueError("finished_at must be greater than or equal to started_at")
        return self


__all__ = [
    "ChangeEvent",
    "ChangeKind",
    "GraduationState",
    "HealthMetrics",
    "HealthState",
    "RunResult",
    "RunStatus",
]
