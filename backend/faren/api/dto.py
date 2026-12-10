"""Frozen HTTP API Data Transfer Objects (DTOs) with cursor pagination and M2c contracts."""

from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from faren.radar.models import ChangeKind, GraduationState, HealthState, RunStatus
from faren.records.models import (
    DISALLOWED_KEY_FIELD_TYPES,
    Expectations,
    RecordSchema,
    RecordStatus,
)
from faren.sources.models import MAX_SUMMARY_LENGTH
from faren.storage.repositories import ExploreSessionState, ProbationOutcome
from faren.time import UtcDatetime

RunRowStatus = Literal[
    "running",
    "ok",
    "fetch_error",
    "extract_error",
    "quarantined",
    "needs_attention",
    "interrupted",
    "sandbox_unavailable",
]
SandboxImagePinSource = Literal["env", "file", "none"]
ExtractorKind = Literal["builtin", "code"]
CanaryDiffStatus = Literal["matched", "mismatch", "missing"]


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


def _validate_unique_non_blank_fields(fields: list[str], *, label: str) -> list[str]:
    seen: set[str] = set()
    for field_name in fields:
        _require_non_blank(field_name, f"{label} item")
        if field_name in seen:
            raise ValueError(f"Duplicate field name {field_name!r} in {label}")
        seen.add(field_name)
    return fields


class HealthResponse(BaseModel):
    """Read-only health check payload reporting SQLite WAL mode, schema, sandbox pin, and LLM."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["ok"] = "ok"
    version: str
    db_journal_mode: str
    schema_version: str | None
    dev_loopback_allow: list[str] = Field(default=[])
    sandbox_image_pin_source: SandboxImagePinSource = "none"
    llm_configured: bool = False


class LatestRunSummaryDTO(BaseModel):
    """Server-computed counts of non-quarantined changes from the latest run (m2 / C1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    new_count: int = Field(..., ge=0)
    changed_count: int = Field(..., ge=0)
    gone_count: int = Field(..., ge=0)
    total_events: int = Field(..., ge=0)

    @field_validator("new_count", "changed_count", "gone_count", "total_events", mode="before")
    @classmethod
    def _validate_counts(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @model_validator(mode="after")
    def _validate_total_events(self) -> LatestRunSummaryDTO:
        expected = self.new_count + self.changed_count + self.gone_count
        if self.total_events != expected:
            raise ValueError(
                f"total_events ({self.total_events}) must equal "
                f"new_count + changed_count + gone_count ({expected})"
            )
        return self


class CanaryDiffRowDTO(BaseModel):
    """Single field-level comparison row emitted by the independent Canary verifier."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    field: str
    canary_value: Any = None
    extractor_value: Any = None
    status: CanaryDiffStatus


class ProbationVerificationDTO(BaseModel):
    """Persisted probation Canary verification record returned by probation & detail APIs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    verification_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    spec_version: int = Field(..., ge=1)
    run_id: str | None = None
    bundle_id: str | None = None
    record_set_fingerprint: str = Field(..., min_length=1)
    outcome: ProbationOutcome
    overlap_score: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)
    grounded_canary_count: int = Field(default=0, ge=0)
    canary_model: str | None = None
    used_distinct_model: bool | None = None
    llm_calls: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    diff_table: list[CanaryDiffRowDTO] = Field(default=[])
    detail: str = ""
    created_at: UtcDatetime

    @field_validator("verification_id", "source_id", "record_set_fingerprint")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator("run_id", "bundle_id", "canary_model")
    @classmethod
    def _validate_optional_non_blank(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None:
            return _require_non_blank(value, info.field_name or "value")
        return value

    @field_validator("diff_table", mode="before")
    @classmethod
    def _coerce_null_diff_table(cls, value: Any) -> Any:
        if value is None:
            return []
        return value

    @field_validator(
        "spec_version",
        "overlap_score",
        "grounded_canary_count",
        "llm_calls",
        "total_tokens",
        mode="before",
    )
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class SourceSummaryDTO(BaseModel):
    """Summary projection of a monitored source returned by ``GET /api/sources``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    seed_url: str = Field(..., min_length=1)
    active_spec_version: int | None = Field(default=None, ge=1)
    extractor_kind: ExtractorKind | None = None
    graduation_state: GraduationState
    health_state: HealthState
    is_stale: bool
    baseline_established: bool
    consecutive_suspect_runs: int = Field(..., ge=0)
    active_record_count: int = Field(..., ge=0)
    probation_verified_runs: int = Field(default=0, ge=0)
    probation_required_runs: int = Field(default=2, ge=1)
    latest_explore_state: ExploreSessionState | None = None
    last_run_at: UtcDatetime | None = None
    last_healthy_at: UtcDatetime | None = None
    last_run_status: RunRowStatus | None = None

    @field_validator("source_id", "name", "seed_url")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator(
        "active_spec_version",
        "consecutive_suspect_runs",
        "active_record_count",
        "probation_verified_runs",
        "probation_required_runs",
        mode="before",
    )
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class SourceDetailDTO(SourceSummaryDTO):
    """Detailed source projection returned by ``GET /api/sources/{source_id}``."""

    record_schema: RecordSchema | None = None
    record_key: list[str] = Field(default=[])
    schema_locked: bool = False
    last_error_message: str | None = None
    latest_run_summary: LatestRunSummaryDTO | None = None
    latest_probation_failure: ProbationVerificationDTO | None = None

    @field_validator("record_key")
    @classmethod
    def _validate_record_key(cls, fields: list[str]) -> list[str]:
        return _validate_unique_non_blank_fields(fields, label="record_key")

    @field_validator("last_error_message")
    @classmethod
    def _validate_last_error_message(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "last_error_message")
        return value


class RecordDTO(BaseModel):
    """Persisted record representation returned by ``GET /api/sources/{source_id}/records``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    record_key: str = Field(..., min_length=1)
    data: dict[str, Any]
    status: RecordStatus
    first_seen: UtcDatetime
    last_seen: UtcDatetime

    @field_validator("record_key")
    @classmethod
    def _validate_record_key(cls, value: str) -> str:
        return _require_non_blank(value, "record_key")

    @model_validator(mode="after")
    def _validate_timestamps(self) -> RecordDTO:
        if self.last_seen < self.first_seen:
            raise ValueError("last_seen must be greater than or equal to first_seen")
        return self


class RecordsListResponse(BaseModel):
    """Cursor-paginated records page returned by ``GET /api/sources/{source_id}/records``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    is_stale: bool
    records: list[RecordDTO]
    total_count: int = Field(..., ge=0)
    next_cursor: str | None = None

    @field_validator("source_id")
    @classmethod
    def _validate_source_id(cls, value: str) -> str:
        return _require_non_blank(value, "source_id")

    @field_validator("total_count", mode="before")
    @classmethod
    def _validate_total_count(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @field_validator("next_cursor")
    @classmethod
    def _validate_next_cursor(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "next_cursor")
        return value


class ChangeEventDTO(BaseModel):
    """Structured change event representation returned by ``GET /api/sources/{source_id}/change-events``."""  # noqa: E501

    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    run_id: str = Field(..., min_length=1)
    record_key: str | None = None
    kind: ChangeKind
    changed_fields: list[str]
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    quarantined: bool = False
    created_at: UtcDatetime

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
        return _validate_unique_non_blank_fields(fields, label="changed_fields")


class ChangeEventsListResponse(BaseModel):
    """Cursor-paginated change events page returned by ``GET /api/sources/{source_id}/change-events``."""  # noqa: E501

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    events: list[ChangeEventDTO]
    total_count: int = Field(..., ge=0)
    next_cursor: str | None = None

    @field_validator("source_id")
    @classmethod
    def _validate_source_id(cls, value: str) -> str:
        return _require_non_blank(value, "source_id")

    @field_validator("total_count", mode="before")
    @classmethod
    def _validate_total_count(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @field_validator("next_cursor")
    @classmethod
    def _validate_next_cursor(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "next_cursor")
        return value


class RunTriggerRequest(BaseModel):
    """Request payload for ``POST /api/sources/{source_id}/run`` (M1 accepts ``{}``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class RunTriggerResponse(BaseModel):
    """Result payload returned by ``POST /api/sources/{source_id}/run``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    status: RunStatus
    records_extracted: int = Field(..., ge=0)
    changes_detected: int = Field(..., ge=0)
    health_state: HealthState
    is_stale: bool
    duration_ms: float = Field(..., ge=0.0, allow_inf_nan=False)

    @field_validator("run_id", "source_id")
    @classmethod
    def _validate_required_ids(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "identifier")

    @field_validator("records_extracted", "changes_detected", "duration_ms", mode="before")
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class ExploreCandidateSpecSummaryDTO(BaseModel):
    """Candidate SourceSpec summary shown during preview approval (omits raw extractor source)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = Field(..., ge=1)
    record_schema: RecordSchema
    record_key: list[str] = Field(..., min_length=1)
    expectations: Expectations
    extractor_kind: ExtractorKind
    summary: str = Field(default="", max_length=MAX_SUMMARY_LENGTH)

    @field_validator("version", mode="before")
    @classmethod
    def _validate_version(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @field_validator("record_key")
    @classmethod
    def _validate_record_key(cls, fields: list[str]) -> list[str]:
        return _validate_unique_non_blank_fields(fields, label="record_key")

    @model_validator(mode="after")
    def _validate_record_key_against_schema(self) -> ExploreCandidateSpecSummaryDTO:
        fields_by_name = self.record_schema.field_map()
        for key_field in self.record_key:
            field_def = fields_by_name.get(key_field)
            if field_def is None:
                raise ValueError(f"record_key field {key_field!r} is not defined in record_schema")
            if not field_def.required:
                raise ValueError(f"record_key field {key_field!r} must be a required schema field")
            if field_def.type in DISALLOWED_KEY_FIELD_TYPES:
                raise ValueError(
                    f"record_key field {key_field!r} has disallowed type {field_def.type!r} "
                    "(float and bool fields are forbidden in record_key)"
                )
        return self


class ExploreSessionDTO(BaseModel):
    """Public explore session representation returned by explore status and lifecycle routes."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    state: ExploreSessionState
    goal: str | None = None
    feedback_note: str | None = None
    confirm_schema_reset: bool = False
    snapshot_bundle_id: str | None = None
    candidate_spec: ExploreCandidateSpecSummaryDTO | None = None
    preview_records: list[dict[str, Any]] = Field(default=[])
    preview_record_count: int = Field(default=0, ge=0)
    explorer_model: str | None = None
    turns_used: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    failure_reason: str | None = None
    started_at: UtcDatetime
    finished_at: UtcDatetime | None = None
    updated_at: UtcDatetime

    @field_validator("session_id", "source_id")
    @classmethod
    def _validate_required_ids(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "identifier")

    @field_validator("snapshot_bundle_id", "explorer_model", "failure_reason")
    @classmethod
    def _validate_optional_non_blank(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None:
            return _require_non_blank(value, info.field_name or "value")
        return value

    @field_validator("preview_record_count", "turns_used", "total_tokens", mode="before")
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @model_validator(mode="after")
    def _validate_timestamps(self) -> ExploreSessionDTO:
        if self.updated_at < self.started_at:
            raise ValueError("updated_at must be greater than or equal to started_at")
        if self.finished_at is not None and self.finished_at < self.started_at:
            raise ValueError("finished_at must be greater than or equal to started_at")
        return self


class ExploreStartRequest(BaseModel):
    """Request payload for ``POST /api/sources/explore``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(..., min_length=1, max_length=120)
    seed_url: str = Field(..., min_length=1)
    goal: str | None = Field(default=None, max_length=500)

    @field_validator("name", "seed_url")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")


class ExploreStartResponse(BaseModel):
    """Accepted response returned by ``POST /api/sources/explore``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: SourceSummaryDTO
    session: ExploreSessionDTO


class ExploreApproveRequest(BaseModel):
    """Request payload for ``POST /api/explore-sessions/{session_id}/approve`` (accepts ``{}``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class ExploreApproveResponse(BaseModel):
    """Response payload returned by ``POST /api/explore-sessions/{session_id}/approve``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: SourceDetailDTO
    session: ExploreSessionDTO


class ExploreRejectRequest(BaseModel):
    """Request payload for ``POST /api/explore-sessions/{session_id}/reject``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    feedback_note: str | None = Field(default=None, max_length=500)
    retry: bool = False


class ExploreRejectResponse(BaseModel):
    """Response payload returned by ``POST /api/explore-sessions/{session_id}/reject``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    rejected_session: ExploreSessionDTO
    next_session: ExploreSessionDTO | None = None


class ReExploreRequest(BaseModel):
    """Request payload for ``POST /api/sources/{source_id}/re-explore``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    feedback_note: str | None = Field(default=None, max_length=500)
    confirm_schema_reset: bool = False


class ReplayRequest(BaseModel):
    """Request payload for ``POST /api/sources/{source_id}/replay``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    bundle_id: str = Field(..., min_length=1)

    @field_validator("bundle_id")
    @classmethod
    def _validate_bundle_id(cls, value: str) -> str:
        return _require_non_blank(value, "bundle_id")


class ReplayVerificationResponse(BaseModel):
    """Verification-only deterministic replay outcome returned by ``POST /replay`` (C2)."""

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


class ProbationStatusResponse(BaseModel):
    """Probation verification state and audit history for ``GET /api/sources/{id}/probation``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    active_spec_version: int | None = Field(default=None, ge=1)
    graduation_state: GraduationState
    probation_verified_runs: int = Field(..., ge=0)
    probation_required_runs: int = Field(..., ge=1)
    verifications: list[ProbationVerificationDTO] = Field(default=[])
    latest_failure: ProbationVerificationDTO | None = None

    @field_validator("source_id")
    @classmethod
    def _validate_source_id(cls, value: str) -> str:
        return _require_non_blank(value, "source_id")

    @field_validator(
        "active_spec_version",
        "probation_verified_runs",
        "probation_required_runs",
        mode="before",
    )
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


__all__ = [
    "CanaryDiffRowDTO",
    "CanaryDiffStatus",
    "ChangeEventDTO",
    "ChangeEventsListResponse",
    "ExploreApproveRequest",
    "ExploreApproveResponse",
    "ExploreCandidateSpecSummaryDTO",
    "ExploreRejectRequest",
    "ExploreRejectResponse",
    "ExploreSessionDTO",
    "ExploreStartRequest",
    "ExploreStartResponse",
    "ExtractorKind",
    "HealthResponse",
    "LatestRunSummaryDTO",
    "ProbationStatusResponse",
    "ProbationVerificationDTO",
    "ReExploreRequest",
    "RecordDTO",
    "RecordsListResponse",
    "ReplayRequest",
    "ReplayVerificationResponse",
    "RunRowStatus",
    "RunTriggerRequest",
    "RunTriggerResponse",
    "SandboxImagePinSource",
    "SourceDetailDTO",
    "SourceSummaryDTO",
]
