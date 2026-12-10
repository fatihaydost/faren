"""Frozen M1 HTTP API Data Transfer Objects (DTOs) with cursor pagination."""

from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from faren.radar.models import ChangeKind, GraduationState, HealthState, RunStatus
from faren.records.models import RecordSchema, RecordStatus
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


class HealthResponse(BaseModel):
    """Read-only health check payload reporting SQLite WAL mode, schema version, and loopback allowlist."""  # noqa: E501

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["ok"] = "ok"
    version: str
    db_journal_mode: str
    schema_version: str | None
    dev_loopback_allow: list[str] = Field(default=[])


class SourceSummaryDTO(BaseModel):
    """Summary projection of a monitored source returned by ``GET /api/sources``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    seed_url: str = Field(..., min_length=1)
    active_spec_version: int = Field(..., ge=1)
    graduation_state: GraduationState
    health_state: HealthState
    is_stale: bool
    baseline_established: bool
    consecutive_suspect_runs: int = Field(..., ge=0)
    active_record_count: int = Field(..., ge=0)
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
        mode="before",
    )
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class SourceDetailDTO(SourceSummaryDTO):
    """Detailed source projection returned by ``GET /api/sources/{source_id}``."""

    record_schema: RecordSchema
    record_key: list[str] = Field(..., min_length=1)
    last_error_message: str | None = None

    @field_validator("record_key")
    @classmethod
    def _validate_record_key(cls, fields: list[str]) -> list[str]:
        seen: set[str] = set()
        for field_name in fields:
            _require_non_blank(field_name, "record_key item")
            if field_name in seen:
                raise ValueError(f"Duplicate field name {field_name!r} in record_key")
            seen.add(field_name)
        return fields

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
        seen: set[str] = set()
        for field_name in fields:
            _require_non_blank(field_name, "changed_fields item")
            if field_name in seen:
                raise ValueError(f"Duplicate field name {field_name!r} in changed_fields")
            seen.add(field_name)
        return fields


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


__all__ = [
    "ChangeEventDTO",
    "ChangeEventsListResponse",
    "HealthResponse",
    "RecordDTO",
    "RecordsListResponse",
    "RunRowStatus",
    "RunTriggerRequest",
    "RunTriggerResponse",
    "SourceDetailDTO",
    "SourceSummaryDTO",
]
