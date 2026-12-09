"""Versioned SSEEvent envelope contracts and monotonic sortable ULID generator (spec §3.9, C7)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from faren.ids import (
    _DEFAULT_ULID,
    CROCKFORD_BASE32_ALPHABET,
    MAX_ULID_TIMESTAMP_MS,
    ULID_LENGTH,
    ULID_PATTERN,
    MonotonicULIDGenerator,
    is_valid_ulid,
    new_ulid,
)

_EPOCH: datetime = datetime(1970, 1, 1, tzinfo=UTC)

SSEEventType = Literal[
    "system.heartbeat",
    "run.started",
    "fetch.completed",
    "extract.completed",
    "diff.computed",
    "health.changed",
    "repair.started",
    "repair.completed",
    "analyst.completed",
    "action.pending",
    "run.finished",
]


def _datetime_to_epoch_ms(dt: datetime) -> int:
    delta = dt - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000 + delta.microseconds // 1_000


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    return value


class HeartbeatPayload(BaseModel):
    """Typed payload for ``system.heartbeat`` SSE events (spec §3.9 v1.2)."""

    model_config = ConfigDict(extra="forbid")

    seq: int = Field(..., ge=1)
    server_time: datetime

    @field_validator("seq", mode="before")
    @classmethod
    def _reject_bool_seq(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Boolean value is not allowed for seq")
        return value


class SSEEvent(BaseModel):
    """Versioned typed SSE envelope sent from backend to frontend (spec §3.9 v1.2, C7)."""

    model_config = ConfigDict(extra="forbid")

    v: Literal[1] = 1
    event_id: str = Field(..., min_length=ULID_LENGTH, max_length=ULID_LENGTH, pattern=ULID_PATTERN)
    ts: datetime
    radar_id: str | None = None
    source_id: str | None = None
    run_id: str | None = None
    type: SSEEventType
    payload: dict[str, Any]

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

    @field_validator("radar_id", "source_id", "run_id")
    @classmethod
    def _validate_optional_context_ids(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None:
            return _require_non_blank(value, info.field_name or "identifier")
        return value

    @model_validator(mode="after")
    def _validate_envelope_invariants(self) -> SSEEvent:
        if self.type == "system.heartbeat":
            if self.radar_id is not None or self.source_id is not None or self.run_id is not None:
                raise ValueError(
                    "system.heartbeat events must have radar_id, source_id, and run_id set to None"
                )
            validated_heartbeat = HeartbeatPayload.model_validate(self.payload)
            self.payload = validated_heartbeat.model_dump(mode="json")
        elif self.radar_id is None and self.source_id is None:
            raise ValueError(
                f"Non-heartbeat SSEEvent {self.type!r} requires at least one of "
                "radar_id or source_id"
            )
        return self


def make_heartbeat_event(seq: int, *, now: datetime | None = None) -> SSEEvent:
    """Build a spec §3.9 v1.2 ``system.heartbeat`` SSEEvent envelope."""
    if now is None:
        ts = datetime.now(UTC)
        event_id = _DEFAULT_ULID.generate(_datetime_to_epoch_ms(ts))
    else:
        if now.tzinfo is None or now.utcoffset() is None:
            ts = now.replace(tzinfo=UTC)
        else:
            ts = now.astimezone(UTC)
        event_id = new_ulid(_datetime_to_epoch_ms(ts))

    heartbeat = HeartbeatPayload(seq=seq, server_time=ts)
    return SSEEvent(
        v=1,
        event_id=event_id,
        ts=ts,
        radar_id=None,
        source_id=None,
        run_id=None,
        type="system.heartbeat",
        payload=heartbeat.model_dump(mode="json"),
    )


__all__ = [
    "CROCKFORD_BASE32_ALPHABET",
    "MAX_ULID_TIMESTAMP_MS",
    "ULID_LENGTH",
    "ULID_PATTERN",
    "HeartbeatPayload",
    "MonotonicULIDGenerator",
    "SSEEvent",
    "SSEEventType",
    "is_valid_ulid",
    "make_heartbeat_event",
    "new_ulid",
]
