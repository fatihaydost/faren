"""Versioned SSEEvent envelope contracts and monotonic sortable ULID generator (spec §3.9, C7)."""

from __future__ import annotations

import os
import re
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

CROCKFORD_BASE32_ALPHABET: str = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
ULID_LENGTH: int = 26
ULID_TIMESTAMP_BITS: int = 48
ULID_RANDOM_BITS: int = 80
MAX_ULID_TIMESTAMP_MS: int = (1 << ULID_TIMESTAMP_BITS) - 1
MAX_ULID_RANDOM: int = (1 << ULID_RANDOM_BITS) - 1
ULID_PATTERN: str = r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$"

_ULID_RE: re.Pattern[str] = re.compile(r"[0-7][0-9A-HJKMNP-TV-Z]{25}")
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


def _wall_clock_ms() -> int:
    return time.time_ns() // 1_000_000


def _datetime_to_epoch_ms(dt: datetime) -> int:
    delta = dt - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000 + delta.microseconds // 1_000


def _encode_ulid(ts_ms: int, rand_bits: int) -> str:
    value = (ts_ms << ULID_RANDOM_BITS) | rand_bits
    chars = [""] * ULID_LENGTH
    for idx in range(ULID_LENGTH - 1, -1, -1):
        chars[idx] = CROCKFORD_BASE32_ALPHABET[value & 0x1F]
        value >>= 5
    return "".join(chars)


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    return value


def is_valid_ulid(value: str) -> bool:
    """Return True iff value is a canonical 26-char uppercase Crockford Base32 ULID."""
    return len(value) == ULID_LENGTH and _ULID_RE.fullmatch(value) is not None


class MonotonicULIDGenerator:
    """Thread-safe monotonic ULID generator (48-bit ms timestamp + 80-bit randomness).

    Follows the ULID monotonicity specification:
    - When ``strict_monotonic=True`` (default), any timestamp ``<= _last_ms`` (same
      millisecond or backwards clock skew) reuses ``_last_ms`` and increments the 80-bit
      random component by 1, raising ``OverflowError`` on 80-bit overflow.
    - When ``strict_monotonic=False`` (used for explicit ``now_ms`` calls via
      ``new_ulid(now_ms=...)``), repeated calls for the exact same millisecond remain
      strictly monotonic while switching to a different explicit timestamp encodes that
      exact 48-bit millisecond value with fresh randomness.
    """

    def __init__(
        self,
        *,
        clock_ms: Callable[[], int] | None = None,
        rand_bytes: Callable[[int], bytes] | None = None,
        strict_monotonic: bool = True,
    ) -> None:
        self._lock = threading.Lock()
        self._clock_ms: Callable[[], int] = clock_ms if clock_ms is not None else _wall_clock_ms
        self._rand_bytes: Callable[[int], bytes] = (
            rand_bytes if rand_bytes is not None else os.urandom
        )
        self._strict_monotonic = strict_monotonic
        self._last_ms: int = -1
        self._last_rand: int = 0

    def generate(self, now_ms: int | None = None) -> str:
        """Generate the next 26-char Crockford Base32 ULID."""
        ts_ms = self._clock_ms() if now_ms is None else now_ms
        if isinstance(ts_ms, bool) or not isinstance(ts_ms, int):
            raise TypeError("now_ms must be an integer millisecond timestamp")
        if ts_ms < 0 or ts_ms > MAX_ULID_TIMESTAMP_MS:
            raise ValueError(f"now_ms must be between 0 and {MAX_ULID_TIMESTAMP_MS}, got {ts_ms}")

        with self._lock:
            same_or_skew = self._last_ms >= 0 and (
                (self._strict_monotonic and ts_ms <= self._last_ms)
                or (not self._strict_monotonic and ts_ms == self._last_ms)
            )
            if same_or_skew:
                next_rand = self._last_rand + 1
                if next_rand > MAX_ULID_RANDOM:
                    raise OverflowError("ULID 80-bit monotonic random component overflowed")
                self._last_rand = next_rand
                encoded_ms = self._last_ms
            else:
                raw = self._rand_bytes(10)
                if len(raw) != 10:
                    raise ValueError(f"Expected 10 random bytes for ULID, got {len(raw)}")
                self._last_ms = ts_ms
                self._last_rand = int.from_bytes(raw, "big")
                encoded_ms = ts_ms

            return _encode_ulid(encoded_ms, self._last_rand)


_DEFAULT_ULID = MonotonicULIDGenerator(strict_monotonic=True)
_EXPLICIT_ULID = MonotonicULIDGenerator(strict_monotonic=False)


def new_ulid(now_ms: int | None = None) -> str:
    """Generate a 26-char monotonic, lexicographically time-sortable ULID (C7).

    Wall-clock calls (``now_ms is None``) use a strictly monotonic generator that
    clamps backwards clock skew and increments the 80-bit random component within the
    same millisecond. Explicit ``now_ms`` calls stay strictly monotonic within the same
    millisecond without mutating wall-clock monotonic state across tests.
    """
    if now_ms is None:
        return _DEFAULT_ULID.generate(None)
    return _EXPLICIT_ULID.generate(now_ms)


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
