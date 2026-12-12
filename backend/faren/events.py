"""Domain-level discriminated SSEEvent contracts, factories, and EventPublisher protocol."""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Protocol, runtime_checkable

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationInfo,
    field_validator,
    model_validator,
)

from faren.ids import _DEFAULT_ULID, ULID_LENGTH, ULID_PATTERN, is_valid_ulid, new_ulid
from faren.radar.models import GraduationState, HealthState, RunStatus, RunTriggerKind
from faren.sources.models import SpecAuthor
from faren.time import UtcDatetime, validate_utc_datetime

_EPOCH: datetime = datetime(1970, 1, 1, tzinfo=UTC)

SSEEventType = Literal[
    "system.heartbeat",
    "run.started",
    "fetch.completed",
    "extract.completed",
    "diff.computed",
    "health.changed",
    "explore.updated",
    "graduation.changed",
    "repair.started",
    "repair.completed",
    "analyst.completed",
    "spec.updated",
    "action.pending",
    "run.finished",
]
RepairTriggerEventReason = Literal["extract_error", "empty_drift", "key_drift", "manual"]
RepairCompletedStatus = Literal["succeeded", "failed", "rejected_shadow", "exhausted"]

ExploreSessionState = Literal[
    "running",
    "awaiting_approval",
    "approved",
    "rejected",
    "failed",
]

FetchEventStatus = Literal["ok", "fetch_error"]
ExtractEventStatus = Literal["ok", "extractor_error", "validation_error", "timeout"]
AnalystCompletedStatus = Literal["ok", "fallback_host"]


def _datetime_to_epoch_ms(dt: datetime) -> int:
    delta = dt - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000 + delta.microseconds // 1_000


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


def _resolve_ts_and_event_id(
    *,
    now: datetime | None = None,
    event_id: str | None = None,
) -> tuple[datetime, str]:
    if now is None:
        ts = datetime.now(UTC)
        resolved_id = (
            event_id if event_id is not None else _DEFAULT_ULID.generate(_datetime_to_epoch_ms(ts))
        )
        return ts, resolved_id

    ts = validate_utc_datetime(now)
    resolved_id = event_id if event_id is not None else new_ulid(_datetime_to_epoch_ms(ts))
    return ts, resolved_id


class HeartbeatPayload(BaseModel):
    """Typed payload for ``system.heartbeat`` SSE events (spec §3.9)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    seq: int = Field(..., ge=1)
    server_time: UtcDatetime

    @field_validator("seq", mode="before")
    @classmethod
    def _reject_bool_seq(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class RunStartedPayload(BaseModel):
    """Typed payload for ``run.started`` SSE events."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    spec_version: int = Field(..., ge=1)
    trigger: RunTriggerKind = "manual"

    @field_validator("spec_version", mode="before")
    @classmethod
    def _reject_bool_spec_version(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class FetchCompletedPayload(BaseModel):
    """Typed payload for ``fetch.completed`` SSE events."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    bundle_id: str | None = None
    document_count: int = Field(..., ge=0)
    status: FetchEventStatus
    error_code: str | None = None

    @field_validator("document_count", mode="before")
    @classmethod
    def _reject_bool_document_count(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @field_validator("bundle_id", "error_code")
    @classmethod
    def _validate_optional_strings(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None:
            return _require_non_blank(value, info.field_name or "value")
        return value


class ExtractCompletedPayload(BaseModel):
    """Typed payload for ``extract.completed`` SSE events."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: ExtractEventStatus
    record_count: int = Field(..., ge=0)
    fill_rate: float = Field(..., ge=0.0, le=1.0, allow_inf_nan=False)

    @field_validator("record_count", "fill_rate", mode="before")
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class DiffComputedPayload(BaseModel):
    """Typed payload for ``diff.computed`` SSE events."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    baseline: bool
    new_count: int = Field(..., ge=0)
    changed_count: int = Field(..., ge=0)
    gone_count: int = Field(..., ge=0)
    bulk_summary: bool
    quarantined: bool

    @field_validator("new_count", "changed_count", "gone_count", mode="before")
    @classmethod
    def _validate_counts(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class HealthChangedPayload(BaseModel):
    """Typed payload for ``health.changed`` SSE events."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    previous_state: HealthState
    new_state: HealthState
    reason: str = Field(..., min_length=1)
    consecutive_suspect_runs: int = Field(..., ge=0)

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        return _require_non_blank(value, "reason")

    @field_validator("consecutive_suspect_runs", mode="before")
    @classmethod
    def _validate_consecutive_suspect_runs(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class ExploreUpdatedPayload(BaseModel):
    """Typed payload for ``explore.updated`` SSE events (spec §3.9, M2c)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: str = Field(..., min_length=1)
    state: ExploreSessionState
    turns_used: int = Field(..., ge=0)
    total_tokens: int = Field(..., ge=0)
    preview_record_count: int = Field(default=0, ge=0)
    failure_reason: str | None = None

    @field_validator("session_id")
    @classmethod
    def _validate_session_id(cls, value: str) -> str:
        return _require_non_blank(value, "session_id")

    @field_validator("failure_reason")
    @classmethod
    def _validate_failure_reason(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "failure_reason")
        return value

    @field_validator("turns_used", "total_tokens", "preview_record_count", mode="before")
    @classmethod
    def _validate_counts(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class GraduationChangedPayload(BaseModel):
    """Typed payload for ``graduation.changed`` SSE events (spec §3.9, M2c)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    previous_state: GraduationState
    new_state: GraduationState
    probation_verified_runs: int = Field(..., ge=0)
    probation_required_runs: int = Field(..., ge=1)
    reason: str = Field(..., min_length=1)

    @field_validator("reason")
    @classmethod
    def _validate_reason(cls, value: str) -> str:
        return _require_non_blank(value, "reason")

    @field_validator("probation_verified_runs", "probation_required_runs", mode="before")
    @classmethod
    def _validate_probation_counts(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class RepairStartedPayload(BaseModel):
    """Typed payload for ``repair.started`` SSE events (M4a-2)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    attempt_id: str = Field(..., min_length=1)
    attempt_number: int = Field(..., ge=1, le=2)
    from_spec_version: int = Field(..., ge=1)
    trigger_reason: RepairTriggerEventReason

    @field_validator("attempt_id")
    @classmethod
    def _validate_attempt_id(cls, value: str) -> str:
        return _require_non_blank(value, "attempt_id")

    @field_validator("attempt_number", "from_spec_version", mode="before")
    @classmethod
    def _validate_ints(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class RepairCompletedPayload(BaseModel):
    """Typed payload for ``repair.completed`` SSE events (M4a-2, p6)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    attempt_id: str = Field(..., min_length=1)
    attempt_number: int = Field(..., ge=1, le=2)
    from_spec_version: int = Field(..., ge=1)
    to_spec_version: int | None = Field(default=None, ge=2)
    status: RepairCompletedStatus
    shadow_overlap_score: float | None = Field(default=None, ge=0.0, le=1.0)
    shadow_fill_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    llm_calls: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    detail: str = Field(default="")

    @field_validator("attempt_id")
    @classmethod
    def _validate_attempt_id(cls, value: str) -> str:
        return _require_non_blank(value, "attempt_id")

    @field_validator(
        "attempt_number",
        "from_spec_version",
        "to_spec_version",
        "shadow_overlap_score",
        "shadow_fill_rate",
        "llm_calls",
        "total_tokens",
        mode="before",
    )
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class AnalystCompletedPayload(BaseModel):
    """Typed payload for ``analyst.completed`` SSE events (spec §3.9, M3)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    brief_id: str = Field(..., min_length=1)
    alert_id: str | None = None
    status: AnalystCompletedStatus
    headline: str = Field(..., min_length=1, max_length=240)
    item_count: int = Field(..., ge=0)
    llm_calls: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)

    @field_validator("brief_id", "headline")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator("alert_id")
    @classmethod
    def _validate_alert_id(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "alert_id")
        return value

    @field_validator("item_count", "llm_calls", "total_tokens", mode="before")
    @classmethod
    def _validate_counts(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class SpecUpdatedPayload(BaseModel):
    """Typed payload for ``spec.updated`` SSE events (manual edit / rollback, M5 S4/r1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    from_version: int = Field(..., ge=1)
    to_version: int = Field(..., ge=2)
    author: SpecAuthor
    rolled_back_to_version: int | None = Field(default=None, ge=1)
    summary: str = Field(..., min_length=1, max_length=500)
    health_state: HealthState

    @field_validator("summary")
    @classmethod
    def _validate_summary(cls, value: str) -> str:
        return _require_non_blank(value, "summary")

    @field_validator("from_version", "to_version", "rolled_back_to_version", mode="before")
    @classmethod
    def _validate_versions(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class ActionPendingPayload(BaseModel):
    """Typed payload for ``action.pending`` SSE events (M6b HITL queue, I1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action_id: str = Field(..., min_length=1)
    brief_id: str | None = None
    server_id: str | None = None
    server_name: str = Field(..., min_length=1, max_length=120)
    tool_name: str = Field(..., min_length=1, max_length=128)
    title: str = Field(..., min_length=1, max_length=160)
    expires_at: UtcDatetime

    @field_validator("action_id", "server_name", "tool_name", "title")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator("brief_id", "server_id")
    @classmethod
    def _validate_optional_ids(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None:
            return _require_non_blank(value, info.field_name or "identifier")
        return value


class RunFinishedPayload(BaseModel):
    """Typed payload for ``run.finished`` SSE events."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: RunStatus
    records_extracted: int = Field(..., ge=0)
    changes_detected: int = Field(..., ge=0)
    health_state: HealthState
    is_stale: bool
    duration_ms: float = Field(..., ge=0.0, allow_inf_nan=False)

    @field_validator("records_extracted", "changes_detected", "duration_ms", mode="before")
    @classmethod
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class _BaseSSEEvent(BaseModel):
    """Shared immutable envelope for all version-1 SSE events."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    v: Literal[1] = 1
    event_id: str = Field(..., min_length=ULID_LENGTH, max_length=ULID_LENGTH, pattern=ULID_PATTERN)
    ts: UtcDatetime
    radar_id: str | None = None

    @field_validator("v", mode="before")
    @classmethod
    def _reject_bool_version(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Boolean value is not allowed for v")
        return value

    @field_validator("event_id")
    @classmethod
    def _validate_event_id(cls, value: str) -> str:
        if not is_valid_ulid(value):
            raise ValueError(
                f"event_id {value!r} must be a canonical 26-char uppercase Crockford Base32 ULID"
            )
        return value

    @field_validator("radar_id")
    @classmethod
    def _validate_radar_id(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "radar_id")
        return value


class _DomainSSEEvent(_BaseSSEEvent):
    """Shared immutable envelope for source/run-scoped M1 domain SSE events."""

    source_id: str = Field(..., min_length=1)
    run_id: str = Field(..., min_length=1)

    @field_validator("source_id", "run_id")
    @classmethod
    def _validate_required_ids(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "identifier")


class _SourceSSEEvent(_BaseSSEEvent):
    """Shared immutable envelope for source-scoped SSE events with optional ``run_id``."""

    source_id: str = Field(..., min_length=1)
    run_id: str | None = None

    @field_validator("source_id")
    @classmethod
    def _validate_source_id(cls, value: str) -> str:
        return _require_non_blank(value, "source_id")

    @field_validator("run_id")
    @classmethod
    def _validate_optional_run_id(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "run_id")
        return value


class SystemHeartbeatEvent(_BaseSSEEvent):
    """Typed ``system.heartbeat`` SSE event envelope."""

    radar_id: None = None
    source_id: None = None
    run_id: None = None
    type: Literal["system.heartbeat"] = "system.heartbeat"
    payload: HeartbeatPayload


class RunStartedEvent(_DomainSSEEvent):
    """Typed ``run.started`` SSE event envelope."""

    type: Literal["run.started"] = "run.started"
    payload: RunStartedPayload


class FetchCompletedEvent(_DomainSSEEvent):
    """Typed ``fetch.completed`` SSE event envelope."""

    type: Literal["fetch.completed"] = "fetch.completed"
    payload: FetchCompletedPayload


class ExtractCompletedEvent(_DomainSSEEvent):
    """Typed ``extract.completed`` SSE event envelope."""

    type: Literal["extract.completed"] = "extract.completed"
    payload: ExtractCompletedPayload


class DiffComputedEvent(_DomainSSEEvent):
    """Typed ``diff.computed`` SSE event envelope."""

    type: Literal["diff.computed"] = "diff.computed"
    payload: DiffComputedPayload


class HealthChangedEvent(_SourceSSEEvent):
    """Typed ``health.changed`` SSE event envelope (run_id may be null for repair/manual events)."""

    type: Literal["health.changed"] = "health.changed"
    payload: HealthChangedPayload


class ExploreUpdatedEvent(_SourceSSEEvent):
    """Typed ``explore.updated`` SSE event envelope."""

    type: Literal["explore.updated"] = "explore.updated"
    payload: ExploreUpdatedPayload


class GraduationChangedEvent(_SourceSSEEvent):
    """Typed ``graduation.changed`` SSE event envelope."""

    type: Literal["graduation.changed"] = "graduation.changed"
    payload: GraduationChangedPayload


class RepairStartedEvent(_SourceSSEEvent):
    """Typed ``repair.started`` SSE event envelope."""

    type: Literal["repair.started"] = "repair.started"
    payload: RepairStartedPayload


class RepairCompletedEvent(_SourceSSEEvent):
    """Typed ``repair.completed`` SSE event envelope."""

    type: Literal["repair.completed"] = "repair.completed"
    payload: RepairCompletedPayload


class AnalystCompletedEvent(_BaseSSEEvent):
    """Typed ``analyst.completed`` SSE event envelope (radar-scoped and/or source-scoped)."""

    source_id: str | None = None
    run_id: str | None = None
    type: Literal["analyst.completed"] = "analyst.completed"
    payload: AnalystCompletedPayload

    @field_validator("source_id", "run_id")
    @classmethod
    def _validate_optional_ids(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None:
            return _require_non_blank(value, info.field_name or "identifier")
        return value

    @model_validator(mode="after")
    def _validate_scope(self) -> AnalystCompletedEvent:
        if self.radar_id is None and self.source_id is None:
            raise ValueError("AnalystCompletedEvent requires at least one of radar_id or source_id")
        return self


class SpecUpdatedEvent(_SourceSSEEvent):
    """Typed ``spec.updated`` SSE event envelope (manual edit or rollback)."""

    type: Literal["spec.updated"] = "spec.updated"
    payload: SpecUpdatedPayload


class ActionPendingEvent(_BaseSSEEvent):
    """Typed ``action.pending`` SSE event envelope (radar-scoped and/or source-scoped, M6b I1)."""

    source_id: str | None = None
    run_id: str | None = None
    type: Literal["action.pending"] = "action.pending"
    payload: ActionPendingPayload

    @field_validator("source_id", "run_id")
    @classmethod
    def _validate_optional_ids(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None:
            return _require_non_blank(value, info.field_name or "identifier")
        return value

    @model_validator(mode="after")
    def _validate_scope(self) -> ActionPendingEvent:
        if self.radar_id is None and self.source_id is None:
            raise ValueError("ActionPendingEvent requires at least one of radar_id or source_id")
        return self


class RunFinishedEvent(_DomainSSEEvent):
    """Typed ``run.finished`` SSE event envelope."""

    type: Literal["run.finished"] = "run.finished"
    payload: RunFinishedPayload


SSEEvent = Annotated[
    SystemHeartbeatEvent
    | RunStartedEvent
    | FetchCompletedEvent
    | ExtractCompletedEvent
    | DiffComputedEvent
    | HealthChangedEvent
    | ExploreUpdatedEvent
    | GraduationChangedEvent
    | RepairStartedEvent
    | RepairCompletedEvent
    | AnalystCompletedEvent
    | SpecUpdatedEvent
    | ActionPendingEvent
    | RunFinishedEvent,
    Field(discriminator="type"),
]

_SSE_EVENT_ADAPTER: TypeAdapter[SSEEvent] = TypeAdapter(SSEEvent)


@runtime_checkable
class EventPublisher(Protocol):
    """Domain-layer publisher interface for typed SSE events."""

    def publish(self, event: SSEEvent) -> int:
        """Publish an ``SSEEvent`` to subscribers and return the number of deliveries."""
        ...


def parse_sse_event(
    data: str | bytes | bytearray | Mapping[str, Any] | SSEEvent,
) -> SSEEvent:
    """Validate JSON text/bytes or a Python mapping into its concrete ``SSEEvent`` model."""
    if isinstance(data, (str, bytes, bytearray)):
        return _SSE_EVENT_ADAPTER.validate_json(data)
    return _SSE_EVENT_ADAPTER.validate_python(data)


def make_heartbeat_event(
    seq: int,
    *,
    now: datetime | None = None,
    event_id: str | None = None,
) -> SystemHeartbeatEvent:
    """Build a spec §3.9 ``system.heartbeat`` SSE event envelope."""
    ts, resolved_id = _resolve_ts_and_event_id(now=now, event_id=event_id)
    return SystemHeartbeatEvent(
        event_id=resolved_id,
        ts=ts,
        payload=HeartbeatPayload(seq=seq, server_time=ts),
    )


def make_run_started_event(
    source_id: str,
    run_id: str,
    *,
    spec_version: int,
    trigger: RunTriggerKind = "manual",
    radar_id: str | None = None,
    now: datetime | None = None,
    event_id: str | None = None,
) -> RunStartedEvent:
    """Build a typed ``run.started`` SSE event envelope."""
    ts, resolved_id = _resolve_ts_and_event_id(now=now, event_id=event_id)
    return RunStartedEvent(
        event_id=resolved_id,
        ts=ts,
        radar_id=radar_id,
        source_id=source_id,
        run_id=run_id,
        payload=RunStartedPayload(spec_version=spec_version, trigger=trigger),
    )


def make_fetch_completed_event(
    source_id: str,
    run_id: str,
    *,
    status: FetchEventStatus,
    document_count: int,
    bundle_id: str | None = None,
    error_code: str | None = None,
    radar_id: str | None = None,
    now: datetime | None = None,
    event_id: str | None = None,
) -> FetchCompletedEvent:
    """Build a typed ``fetch.completed`` SSE event envelope."""
    ts, resolved_id = _resolve_ts_and_event_id(now=now, event_id=event_id)
    return FetchCompletedEvent(
        event_id=resolved_id,
        ts=ts,
        radar_id=radar_id,
        source_id=source_id,
        run_id=run_id,
        payload=FetchCompletedPayload(
            bundle_id=bundle_id,
            document_count=document_count,
            status=status,
            error_code=error_code,
        ),
    )


def make_extract_completed_event(
    source_id: str,
    run_id: str,
    *,
    status: ExtractEventStatus,
    record_count: int,
    fill_rate: float,
    radar_id: str | None = None,
    now: datetime | None = None,
    event_id: str | None = None,
) -> ExtractCompletedEvent:
    """Build a typed ``extract.completed`` SSE event envelope."""
    ts, resolved_id = _resolve_ts_and_event_id(now=now, event_id=event_id)
    return ExtractCompletedEvent(
        event_id=resolved_id,
        ts=ts,
        radar_id=radar_id,
        source_id=source_id,
        run_id=run_id,
        payload=ExtractCompletedPayload(
            status=status,
            record_count=record_count,
            fill_rate=fill_rate,
        ),
    )


def make_diff_computed_event(
    source_id: str,
    run_id: str,
    *,
    baseline: bool,
    new_count: int,
    changed_count: int,
    gone_count: int,
    bulk_summary: bool,
    quarantined: bool,
    radar_id: str | None = None,
    now: datetime | None = None,
    event_id: str | None = None,
) -> DiffComputedEvent:
    """Build a typed ``diff.computed`` SSE event envelope."""
    ts, resolved_id = _resolve_ts_and_event_id(now=now, event_id=event_id)
    return DiffComputedEvent(
        event_id=resolved_id,
        ts=ts,
        radar_id=radar_id,
        source_id=source_id,
        run_id=run_id,
        payload=DiffComputedPayload(
            baseline=baseline,
            new_count=new_count,
            changed_count=changed_count,
            gone_count=gone_count,
            bulk_summary=bulk_summary,
            quarantined=quarantined,
        ),
    )


def make_health_changed_event(
    source_id: str,
    run_id: str | None = None,
    *,
    previous_state: HealthState,
    new_state: HealthState,
    reason: str,
    consecutive_suspect_runs: int,
    radar_id: str | None = None,
    now: datetime | None = None,
    event_id: str | None = None,
) -> HealthChangedEvent:
    """Build a typed ``health.changed`` SSE event envelope."""
    ts, resolved_id = _resolve_ts_and_event_id(now=now, event_id=event_id)
    return HealthChangedEvent(
        event_id=resolved_id,
        ts=ts,
        radar_id=radar_id,
        source_id=source_id,
        run_id=run_id,
        payload=HealthChangedPayload(
            previous_state=previous_state,
            new_state=new_state,
            reason=reason,
            consecutive_suspect_runs=consecutive_suspect_runs,
        ),
    )


def make_explore_updated_event(
    source_id: str,
    *,
    session_id: str,
    state: ExploreSessionState,
    turns_used: int,
    total_tokens: int,
    preview_record_count: int = 0,
    failure_reason: str | None = None,
    run_id: str | None = None,
    radar_id: str | None = None,
    now: datetime | None = None,
    event_id: str | None = None,
) -> ExploreUpdatedEvent:
    """Build a typed ``explore.updated`` SSE event envelope."""
    ts, resolved_id = _resolve_ts_and_event_id(now=now, event_id=event_id)
    return ExploreUpdatedEvent(
        event_id=resolved_id,
        ts=ts,
        radar_id=radar_id,
        source_id=source_id,
        run_id=run_id,
        payload=ExploreUpdatedPayload(
            session_id=session_id,
            state=state,
            turns_used=turns_used,
            total_tokens=total_tokens,
            preview_record_count=preview_record_count,
            failure_reason=failure_reason,
        ),
    )


def make_graduation_changed_event(
    source_id: str,
    *,
    previous_state: GraduationState,
    new_state: GraduationState,
    probation_verified_runs: int,
    probation_required_runs: int,
    reason: str,
    run_id: str | None = None,
    radar_id: str | None = None,
    now: datetime | None = None,
    event_id: str | None = None,
) -> GraduationChangedEvent:
    """Build a typed ``graduation.changed`` SSE event envelope."""
    ts, resolved_id = _resolve_ts_and_event_id(now=now, event_id=event_id)
    return GraduationChangedEvent(
        event_id=resolved_id,
        ts=ts,
        radar_id=radar_id,
        source_id=source_id,
        run_id=run_id,
        payload=GraduationChangedPayload(
            previous_state=previous_state,
            new_state=new_state,
            probation_verified_runs=probation_verified_runs,
            probation_required_runs=probation_required_runs,
            reason=reason,
        ),
    )


def make_repair_started_event(
    source_id: str,
    *,
    attempt_id: str,
    attempt_number: int,
    from_spec_version: int,
    trigger_reason: RepairTriggerEventReason,
    run_id: str | None = None,
    radar_id: str | None = None,
    now: datetime | None = None,
    event_id: str | None = None,
) -> RepairStartedEvent:
    """Build a typed ``repair.started`` SSE event envelope."""
    ts, resolved_id = _resolve_ts_and_event_id(now=now, event_id=event_id)
    return RepairStartedEvent(
        event_id=resolved_id,
        ts=ts,
        radar_id=radar_id,
        source_id=source_id,
        run_id=run_id,
        payload=RepairStartedPayload(
            attempt_id=attempt_id,
            attempt_number=attempt_number,
            from_spec_version=from_spec_version,
            trigger_reason=trigger_reason,
        ),
    )


def make_repair_completed_event(
    source_id: str,
    *,
    attempt_id: str,
    attempt_number: int,
    from_spec_version: int,
    to_spec_version: int | None,
    status: RepairCompletedStatus,
    shadow_overlap_score: float | None = None,
    shadow_fill_rate: float | None = None,
    llm_calls: int = 0,
    total_tokens: int = 0,
    detail: str = "",
    run_id: str | None = None,
    radar_id: str | None = None,
    now: datetime | None = None,
    event_id: str | None = None,
) -> RepairCompletedEvent:
    """Build a typed ``repair.completed`` SSE event envelope."""
    ts, resolved_id = _resolve_ts_and_event_id(now=now, event_id=event_id)
    return RepairCompletedEvent(
        event_id=resolved_id,
        ts=ts,
        radar_id=radar_id,
        source_id=source_id,
        run_id=run_id,
        payload=RepairCompletedPayload(
            attempt_id=attempt_id,
            attempt_number=attempt_number,
            from_spec_version=from_spec_version,
            to_spec_version=to_spec_version,
            status=status,
            shadow_overlap_score=shadow_overlap_score,
            shadow_fill_rate=shadow_fill_rate,
            llm_calls=llm_calls,
            total_tokens=total_tokens,
            detail=detail,
        ),
    )


def make_analyst_completed_event(
    *,
    brief_id: str,
    alert_id: str | None = None,
    status: AnalystCompletedStatus,
    headline: str,
    item_count: int,
    llm_calls: int = 0,
    total_tokens: int = 0,
    radar_id: str | None = None,
    source_id: str | None = None,
    run_id: str | None = None,
    now: datetime | None = None,
    event_id: str | None = None,
) -> AnalystCompletedEvent:
    """Build a typed ``analyst.completed`` SSE event envelope."""
    ts, resolved_id = _resolve_ts_and_event_id(now=now, event_id=event_id)
    return AnalystCompletedEvent(
        event_id=resolved_id,
        ts=ts,
        radar_id=radar_id,
        source_id=source_id,
        run_id=run_id,
        payload=AnalystCompletedPayload(
            brief_id=brief_id,
            alert_id=alert_id,
            status=status,
            headline=headline,
            item_count=item_count,
            llm_calls=llm_calls,
            total_tokens=total_tokens,
        ),
    )


def make_spec_updated_event(
    source_id: str,
    *,
    from_version: int,
    to_version: int,
    author: SpecAuthor,
    summary: str,
    health_state: HealthState,
    rolled_back_to_version: int | None = None,
    run_id: str | None = None,
    radar_id: str | None = None,
    now: datetime | None = None,
    event_id: str | None = None,
) -> SpecUpdatedEvent:
    """Build a typed ``spec.updated`` SSE event envelope (M5 S4/r1)."""
    ts, resolved_id = _resolve_ts_and_event_id(now=now, event_id=event_id)
    return SpecUpdatedEvent(
        event_id=resolved_id,
        ts=ts,
        radar_id=radar_id,
        source_id=source_id,
        run_id=run_id,
        payload=SpecUpdatedPayload(
            from_version=from_version,
            to_version=to_version,
            author=author,
            rolled_back_to_version=rolled_back_to_version,
            summary=summary,
            health_state=health_state,
        ),
    )


def make_action_pending_event(
    *,
    action_id: str,
    server_name: str,
    tool_name: str,
    title: str,
    expires_at: datetime,
    brief_id: str | None = None,
    server_id: str | None = None,
    radar_id: str | None = None,
    source_id: str | None = None,
    run_id: str | None = None,
    now: datetime | None = None,
    event_id: str | None = None,
) -> ActionPendingEvent:
    """Build a typed ``action.pending`` SSE event envelope (M6b I1)."""
    ts, resolved_id = _resolve_ts_and_event_id(now=now, event_id=event_id)
    return ActionPendingEvent(
        event_id=resolved_id,
        ts=ts,
        radar_id=radar_id,
        source_id=source_id,
        run_id=run_id,
        payload=ActionPendingPayload(
            action_id=action_id,
            brief_id=brief_id,
            server_id=server_id,
            server_name=server_name,
            tool_name=tool_name,
            title=title,
            expires_at=validate_utc_datetime(expires_at),
        ),
    )


def persist_sse_event_in_tx(
    conn: sqlite3.Connection,
    event: SSEEvent,
    *,
    secrets: Sequence[str] = (),
) -> bool:
    """Persist any non-heartbeat ``SSEEvent`` into ``run_events`` inside the caller's tx (M5 C6).

    Returns True when a row was inserted, or False for ephemeral ``system.heartbeat`` events.
    Uses the exact same ULID ``event_id`` published post-commit on SSE.
    """
    if isinstance(event, SystemHeartbeatEvent):
        return False
    source_id = event.source_id
    radar_id = event.radar_id
    if source_id is None and radar_id is None:
        return False

    from faren.storage.repositories import RunEventRepository

    RunEventRepository.insert(
        conn,
        event_id=event.event_id,
        source_id=source_id,
        radar_id=radar_id,
        run_id=event.run_id,
        event_type=event.type,
        payload=event.payload.model_dump(mode="json"),
        created_at=event.ts,
        secrets=secrets,
    )
    return True


def make_run_finished_event(
    source_id: str,
    run_id: str,
    *,
    status: RunStatus,
    records_extracted: int,
    changes_detected: int,
    health_state: HealthState,
    is_stale: bool,
    duration_ms: float,
    radar_id: str | None = None,
    now: datetime | None = None,
    event_id: str | None = None,
) -> RunFinishedEvent:
    """Build a typed ``run.finished`` SSE event envelope."""
    ts, resolved_id = _resolve_ts_and_event_id(now=now, event_id=event_id)
    return RunFinishedEvent(
        event_id=resolved_id,
        ts=ts,
        radar_id=radar_id,
        source_id=source_id,
        run_id=run_id,
        payload=RunFinishedPayload(
            status=status,
            records_extracted=records_extracted,
            changes_detected=changes_detected,
            health_state=health_state,
            is_stale=is_stale,
            duration_ms=duration_ms,
        ),
    )


__all__ = [
    "ActionPendingEvent",
    "ActionPendingPayload",
    "AnalystCompletedEvent",
    "AnalystCompletedPayload",
    "AnalystCompletedStatus",
    "DiffComputedEvent",
    "DiffComputedPayload",
    "EventPublisher",
    "ExploreSessionState",
    "ExploreUpdatedEvent",
    "ExploreUpdatedPayload",
    "ExtractCompletedEvent",
    "ExtractCompletedPayload",
    "ExtractEventStatus",
    "FetchCompletedEvent",
    "FetchCompletedPayload",
    "FetchEventStatus",
    "GraduationChangedEvent",
    "GraduationChangedPayload",
    "HealthChangedEvent",
    "HealthChangedPayload",
    "HeartbeatPayload",
    "RepairCompletedEvent",
    "RepairCompletedPayload",
    "RepairCompletedStatus",
    "RepairStartedEvent",
    "RepairStartedPayload",
    "RepairTriggerEventReason",
    "RunFinishedEvent",
    "RunFinishedPayload",
    "RunStartedEvent",
    "RunStartedPayload",
    "RunTriggerKind",
    "SSEEvent",
    "SSEEventType",
    "SpecUpdatedEvent",
    "SpecUpdatedPayload",
    "SystemHeartbeatEvent",
    "make_action_pending_event",
    "make_analyst_completed_event",
    "make_diff_computed_event",
    "make_explore_updated_event",
    "make_extract_completed_event",
    "make_fetch_completed_event",
    "make_graduation_changed_event",
    "make_health_changed_event",
    "make_heartbeat_event",
    "make_repair_completed_event",
    "make_repair_started_event",
    "make_run_finished_event",
    "make_run_started_event",
    "make_spec_updated_event",
    "parse_sse_event",
    "persist_sse_event_in_tx",
]
