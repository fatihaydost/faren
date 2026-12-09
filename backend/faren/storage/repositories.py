"""Transactional SQLite repositories, row models, and opaque pagination cursors.

All repository methods execute synchronously on the caller-owned ``sqlite3.Connection``
inside an outer transaction (e.g. ``await db.run(...)``) and NEVER call ``commit()`` or
``rollback()``.
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from faren.radar.models import (
    ChangeEvent,
    ChangeKind,
    GraduationState,
    HealthMetrics,
    HealthState,
    RunResult,
)
from faren.records.models import Record, RecordStatus
from faren.sources.models import SnapshotBundle, SourceSpec
from faren.time import UtcDatetime, format_sqlite_utc, parse_sqlite_utc, validate_utc_datetime

RunRowStatus = Literal[
    "running",
    "ok",
    "fetch_error",
    "extract_error",
    "quarantined",
    "needs_attention",
    "interrupted",
]
RecordStatusFilter = Literal["all", "active", "gone"]

DEFAULT_STALE_RUN_ERROR_MESSAGE: str = (
    "Run interrupted by unexpected process termination before completion"
)

_CURSOR_VERSION: int = 1
_MAX_CURSOR_LENGTH: int = 8192
_BASE64URL_UNPADDED_RE: re.Pattern[str] = re.compile(r"[A-Za-z0-9_-]+")
_DELETE_CHUNK_SIZE: int = 500


class InvalidCursorError(ValueError):
    """Raised when a pagination cursor string is malformed, corrupted, or wrong-typed."""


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


def _validate_positive_limit(limit: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError(f"limit must be a positive integer, got {limit!r}")
    return limit


def _encode_cursor_payload(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor_payload(cursor: str) -> dict[str, Any]:
    if not isinstance(cursor, str) or not cursor or len(cursor) > _MAX_CURSOR_LENGTH:
        raise InvalidCursorError("Cursor must be a non-empty bounded string")
    if _BASE64URL_UNPADDED_RE.fullmatch(cursor) is None:
        raise InvalidCursorError("Cursor contains invalid base64url characters")
    if len(cursor) % 4 == 1:
        raise InvalidCursorError("Cursor has invalid base64url length")

    padded = cursor + ("=" * ((-len(cursor)) % 4))
    try:
        raw_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
        raw_text = raw_bytes.decode("utf-8")
        parsed = json.loads(raw_text)
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise InvalidCursorError("Cursor payload could not be decoded") from exc

    if not isinstance(parsed, dict):
        raise InvalidCursorError("Cursor payload must decode to a JSON object")
    version = parsed.get("v")
    if type(version) is not int or version != _CURSOR_VERSION:
        raise InvalidCursorError("Unsupported cursor version")
    return cast(dict[str, Any], parsed)


def encode_record_cursor(record_key: str) -> str:
    """Encode an opaque base64url cursor for ``RecordRepository.list_paginated``."""
    _require_non_blank(record_key, "record_key")
    return _encode_cursor_payload({"v": _CURSOR_VERSION, "t": "records", "k": record_key})


def decode_record_cursor(cursor: str) -> str:
    """Decode and validate an opaque ``records`` cursor, returning its ``record_key``."""
    payload = _decode_cursor_payload(cursor)
    if set(payload.keys()) != {"v", "t", "k"} or payload.get("t") != "records":
        raise InvalidCursorError("Cursor is not a valid records pagination cursor")
    record_key = payload.get("k")
    if not isinstance(record_key, str) or not record_key.strip():
        raise InvalidCursorError("Records cursor key must be a non-blank string")
    return record_key


def encode_change_event_cursor(*, created_at: datetime, event_id: str) -> str:
    """Encode an opaque base64url cursor for ``ChangeEventRepository.list_paginated``."""
    _require_non_blank(event_id, "event_id")
    created_at_utc = format_sqlite_utc(created_at)
    return _encode_cursor_payload(
        {"v": _CURSOR_VERSION, "t": "change_events", "c": created_at_utc, "e": event_id}
    )


def decode_change_event_cursor(cursor: str) -> tuple[datetime, str]:
    """Decode and validate an opaque ``change_events`` cursor into ``(created_at, event_id)``."""
    payload = _decode_cursor_payload(cursor)
    if set(payload.keys()) != {"v", "t", "c", "e"} or payload.get("t") != "change_events":
        raise InvalidCursorError("Cursor is not a valid change_events pagination cursor")
    created_raw = payload.get("c")
    event_id = payload.get("e")
    if not isinstance(created_raw, str) or not isinstance(event_id, str) or not event_id.strip():
        raise InvalidCursorError("Change events cursor fields must be non-blank strings")
    try:
        parsed_dt = parse_sqlite_utc(created_raw)
    except (TypeError, ValueError) as exc:
        raise InvalidCursorError("Change events cursor timestamp is invalid") from exc
    if format_sqlite_utc(parsed_dt) != created_raw:
        raise InvalidCursorError("Change events cursor timestamp must be canonical UTC")
    return parsed_dt, event_id


def _dumps_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


class SourceRow(BaseModel):
    """Persisted representation of a row in the ``sources`` table."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    active_spec_version: int = Field(default=1, ge=1)
    graduation_state: GraduationState = "exploring"
    health_state: HealthState = "healthy"
    baseline_established: bool = False
    consecutive_suspect_runs: int = Field(default=0, ge=0)
    last_healthy_bundle_id: str | None = None
    last_run_at: UtcDatetime | None = None
    last_healthy_at: UtcDatetime | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @field_validator("source_id", "name")
    @classmethod
    def _validate_required_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "value")

    @field_validator("last_healthy_bundle_id")
    @classmethod
    def _validate_optional_bundle_id(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "last_healthy_bundle_id")
        return value

    @field_validator("active_spec_version", "consecutive_suspect_runs", mode="before")
    @classmethod
    def _validate_int_fields(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @model_validator(mode="after")
    def _validate_timestamps(self) -> SourceRow:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must be greater than or equal to created_at")
        return self

    @property
    def is_stale(self) -> bool:
        """Derived staleness flag: True whenever health_state is not 'healthy'."""
        return self.health_state != "healthy"


class SourceSpecRow(BaseModel):
    """Persisted representation of a versioned row in the ``source_specs`` table."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(..., min_length=1)
    version: int = Field(..., ge=1)
    spec: SourceSpec
    created_at: UtcDatetime

    @field_validator("source_id")
    @classmethod
    def _validate_source_id(cls, value: str) -> str:
        return _require_non_blank(value, "source_id")

    @field_validator("version", mode="before")
    @classmethod
    def _validate_version(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @model_validator(mode="after")
    def _validate_spec_version_matches(self) -> SourceSpecRow:
        if self.spec.version != self.version:
            raise ValueError(
                f"SourceSpecRow.version ({self.version}) must match spec.version "
                f"({self.spec.version})"
            )
        return self


class SnapshotRow(BaseModel):
    """Persisted representation of a row in the ``snapshots`` table."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    bundle_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    fetched_at: UtcDatetime
    bundle: SnapshotBundle
    pinned: bool = False

    @field_validator("bundle_id", "source_id")
    @classmethod
    def _validate_required_ids(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "identifier")

    @model_validator(mode="after")
    def _validate_bundle_consistency(self) -> SnapshotRow:
        if self.bundle.bundle_id != self.bundle_id:
            raise ValueError("SnapshotRow.bundle_id must match bundle.bundle_id")
        if self.bundle.source_id != self.source_id:
            raise ValueError("SnapshotRow.source_id must match bundle.source_id")
        if self.bundle.fetched_at != self.fetched_at:
            raise ValueError("SnapshotRow.fetched_at must match bundle.fetched_at")
        return self


class RunRow(BaseModel):
    """Persisted lifecycle row in the ``runs`` table (supports in-flight ``status='running'``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    spec_version: int = Field(..., ge=1)
    status: RunRowStatus
    started_at: UtcDatetime
    finished_at: UtcDatetime | None = None
    duration_ms: float | None = Field(default=None, ge=0.0, allow_inf_nan=False)
    records_extracted: int = Field(default=0, ge=0)
    changes_detected: int = Field(default=0, ge=0)
    llm_calls: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    health_metrics: HealthMetrics | None = None
    error_message: str | None = None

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
    def _validate_numerics(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)

    @model_validator(mode="after")
    def _validate_lifecycle_consistency(self) -> RunRow:
        if self.status == "running" and (
            self.finished_at is not None or self.duration_ms is not None
        ):
            raise ValueError("RunRow with status='running' cannot set finished_at or duration_ms")
        if self.finished_at is not None and self.finished_at < self.started_at:
            raise ValueError("finished_at must be greater than or equal to started_at")
        return self

    @classmethod
    def from_run_result(cls, result: RunResult) -> RunRow:
        """Build a terminal ``RunRow`` from a completed ``RunResult``."""
        return cls(
            run_id=result.run_id,
            source_id=result.source_id,
            spec_version=result.spec_version,
            status=result.status,
            started_at=result.started_at,
            finished_at=result.finished_at,
            duration_ms=result.duration_ms,
            records_extracted=result.records_extracted,
            changes_detected=result.changes_detected,
            llm_calls=result.llm_calls,
            total_tokens=result.total_tokens,
            health_metrics=result.health_metrics,
            error_message=result.error_message,
        )

    def to_run_result(self) -> RunResult:
        """Convert a completed ``RunRow`` into a ``RunResult``."""
        if self.status == "running":
            raise ValueError("Cannot convert an in-flight 'running' RunRow to RunResult")
        if self.finished_at is None or self.duration_ms is None:
            raise ValueError("Completed RunRow requires finished_at and duration_ms for RunResult")
        return RunResult(
            run_id=self.run_id,
            source_id=self.source_id,
            spec_version=self.spec_version,
            status=self.status,
            started_at=self.started_at,
            finished_at=self.finished_at,
            duration_ms=self.duration_ms,
            records_extracted=self.records_extracted,
            changes_detected=self.changes_detected,
            llm_calls=self.llm_calls,
            total_tokens=self.total_tokens,
            health_metrics=self.health_metrics,
            error_message=self.error_message,
        )


@dataclass(frozen=True, slots=True)
class RecordPage:
    """Cursor-paginated slice of ``Record`` rows for a source."""

    items: list[Record]
    total_count: int
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class ChangeEventPage:
    """Cursor-paginated slice of ``ChangeEvent`` rows for a source."""

    items: list[ChangeEvent]
    total_count: int
    next_cursor: str | None


def _row_to_source(row: sqlite3.Row) -> SourceRow:
    last_run_raw = row["last_run_at"]
    last_healthy_raw = row["last_healthy_at"]
    last_bundle_raw = row["last_healthy_bundle_id"]
    return SourceRow(
        source_id=str(row["source_id"]),
        name=str(row["name"]),
        active_spec_version=int(row["active_spec_version"]),
        graduation_state=cast(GraduationState, str(row["graduation_state"])),
        health_state=cast(HealthState, str(row["health_state"])),
        baseline_established=bool(row["baseline_established"]),
        consecutive_suspect_runs=int(row["consecutive_suspect_runs"]),
        last_healthy_bundle_id=str(last_bundle_raw) if last_bundle_raw is not None else None,
        last_run_at=parse_sqlite_utc(str(last_run_raw)) if last_run_raw is not None else None,
        last_healthy_at=(
            parse_sqlite_utc(str(last_healthy_raw)) if last_healthy_raw is not None else None
        ),
        created_at=parse_sqlite_utc(str(row["created_at"])),
        updated_at=parse_sqlite_utc(str(row["updated_at"])),
    )


def _row_to_source_spec_row(row: sqlite3.Row) -> SourceSpecRow:
    return SourceSpecRow(
        source_id=str(row["source_id"]),
        version=int(row["version"]),
        spec=SourceSpec.model_validate_json(str(row["spec_json"])),
        created_at=parse_sqlite_utc(str(row["created_at"])),
    )


def _row_to_snapshot(row: sqlite3.Row) -> SnapshotRow:
    return SnapshotRow(
        bundle_id=str(row["bundle_id"]),
        source_id=str(row["source_id"]),
        fetched_at=parse_sqlite_utc(str(row["fetched_at"])),
        bundle=SnapshotBundle.model_validate_json(str(row["bundle_json"])),
        pinned=bool(row["pinned"]),
    )


def _row_to_record(row: sqlite3.Row) -> Record:
    parsed_data = json.loads(str(row["data_json"]))
    if not isinstance(parsed_data, dict):
        raise ValueError("Persisted record data_json must decode to a JSON object")
    return Record(
        record_key=str(row["record_key"]),
        data=cast(dict[str, Any], parsed_data),
        status=cast(RecordStatus, str(row["status"])),
        first_seen=parse_sqlite_utc(str(row["first_seen"])),
        last_seen=parse_sqlite_utc(str(row["last_seen"])),
    )


def _row_to_change_event(row: sqlite3.Row) -> ChangeEvent:
    changed_fields_parsed = json.loads(str(row["changed_fields_json"]))
    before_raw = row["before_json"]
    after_raw = row["after_json"]
    record_key_raw = row["record_key"]
    return ChangeEvent(
        event_id=str(row["event_id"]),
        source_id=str(row["source_id"]),
        run_id=str(row["run_id"]),
        record_key=str(record_key_raw) if record_key_raw is not None else None,
        kind=cast(ChangeKind, str(row["kind"])),
        changed_fields=cast(list[str], changed_fields_parsed),
        before=cast(dict[str, Any], json.loads(str(before_raw)))
        if before_raw is not None
        else None,
        after=cast(dict[str, Any], json.loads(str(after_raw))) if after_raw is not None else None,
        quarantined=bool(row["quarantined"]),
        created_at=parse_sqlite_utc(str(row["created_at"])),
    )


def _row_to_run(row: sqlite3.Row) -> RunRow:
    finished_raw = row["finished_at"]
    duration_raw = row["duration_ms"]
    metrics_raw = row["health_metrics_json"]
    error_raw = row["error_message"]
    return RunRow(
        run_id=str(row["run_id"]),
        source_id=str(row["source_id"]),
        spec_version=int(row["spec_version"]),
        status=cast(RunRowStatus, str(row["status"])),
        started_at=parse_sqlite_utc(str(row["started_at"])),
        finished_at=parse_sqlite_utc(str(finished_raw)) if finished_raw is not None else None,
        duration_ms=float(duration_raw) if duration_raw is not None else None,
        records_extracted=int(row["records_extracted"]),
        changes_detected=int(row["changes_detected"]),
        llm_calls=int(row["llm_calls"]),
        total_tokens=int(row["total_tokens"]),
        health_metrics=(
            HealthMetrics.model_validate_json(str(metrics_raw)) if metrics_raw is not None else None
        ),
        error_message=str(error_raw) if error_raw is not None else None,
    )


class SourceRepository:
    """Transactional CRUD repository for the ``sources`` table."""

    @staticmethod
    def insert(conn: sqlite3.Connection, source: SourceRow) -> SourceRow:
        """Insert a new source row; raises ``IntegrityError`` on duplicate ``source_id``."""
        conn.execute(
            """
            INSERT INTO sources (
                source_id,
                name,
                active_spec_version,
                graduation_state,
                health_state,
                baseline_established,
                consecutive_suspect_runs,
                last_healthy_bundle_id,
                last_run_at,
                last_healthy_at,
                created_at,
                updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                source.source_id,
                source.name,
                source.active_spec_version,
                source.graduation_state,
                source.health_state,
                int(source.baseline_established),
                source.consecutive_suspect_runs,
                source.last_healthy_bundle_id,
                format_sqlite_utc(source.last_run_at) if source.last_run_at is not None else None,
                (
                    format_sqlite_utc(source.last_healthy_at)
                    if source.last_healthy_at is not None
                    else None
                ),
                format_sqlite_utc(source.created_at),
                format_sqlite_utc(source.updated_at),
            ),
        )
        return source

    @staticmethod
    def get(conn: sqlite3.Connection, source_id: str) -> SourceRow | None:
        """Return a source row by ``source_id``, or ``None`` if not found."""
        row = conn.execute(
            """
            SELECT source_id, name, active_spec_version, graduation_state, health_state,
                   baseline_established, consecutive_suspect_runs, last_healthy_bundle_id,
                   last_run_at, last_healthy_at, created_at, updated_at
            FROM sources
            WHERE source_id = ?
            """,
            (source_id,),
        ).fetchone()
        return _row_to_source(row) if row is not None else None

    @staticmethod
    def list_all(conn: sqlite3.Connection) -> list[SourceRow]:
        """Return all persisted sources ordered by ``created_at ASC, source_id ASC``."""
        rows = conn.execute(
            """
            SELECT source_id, name, active_spec_version, graduation_state, health_state,
                   baseline_established, consecutive_suspect_runs, last_healthy_bundle_id,
                   last_run_at, last_healthy_at, created_at, updated_at
            FROM sources
            ORDER BY created_at ASC, source_id ASC
            """
        ).fetchall()
        return [_row_to_source(row) for row in rows]

    @staticmethod
    def update(conn: sqlite3.Connection, source: SourceRow) -> SourceRow:
        """Update an existing source row; raises ``LookupError`` if ``source_id`` is missing."""
        validated = SourceRow.model_validate(source.model_dump())
        cursor = conn.execute(
            """
            UPDATE sources
            SET name = ?,
                active_spec_version = ?,
                graduation_state = ?,
                health_state = ?,
                baseline_established = ?,
                consecutive_suspect_runs = ?,
                last_healthy_bundle_id = ?,
                last_run_at = ?,
                last_healthy_at = ?,
                updated_at = ?
            WHERE source_id = ?
            """,
            (
                validated.name,
                validated.active_spec_version,
                validated.graduation_state,
                validated.health_state,
                int(validated.baseline_established),
                validated.consecutive_suspect_runs,
                validated.last_healthy_bundle_id,
                (
                    format_sqlite_utc(validated.last_run_at)
                    if validated.last_run_at is not None
                    else None
                ),
                (
                    format_sqlite_utc(validated.last_healthy_at)
                    if validated.last_healthy_at is not None
                    else None
                ),
                format_sqlite_utc(validated.updated_at),
                validated.source_id,
            ),
        )
        if cursor.rowcount == 0:
            raise LookupError(f"Source not found: {validated.source_id}")
        return validated

    @staticmethod
    def delete(conn: sqlite3.Connection, source_id: str) -> bool:
        """Delete a source by ``source_id`` (cascades to child tables); return True if deleted."""
        cursor = conn.execute("DELETE FROM sources WHERE source_id = ?", (source_id,))
        return cursor.rowcount > 0

    @staticmethod
    def get_active_record_count(conn: sqlite3.Connection, source_id: str) -> int:
        """Return the number of ``status='active'`` records for ``source_id``."""
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM records WHERE source_id = ? AND status = 'active'",
            (source_id,),
        ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    @staticmethod
    def get_active_record_counts(conn: sqlite3.Connection) -> dict[str, int]:
        """Return a mapping of ``source_id -> active record count`` for all sources with rows."""
        rows = conn.execute(
            """
            SELECT source_id, COUNT(*) AS cnt
            FROM records
            WHERE status = 'active'
            GROUP BY source_id
            """
        ).fetchall()
        return {str(row["source_id"]): int(row["cnt"]) for row in rows}


class SourceSpecRepository:
    """Transactional CRUD repository for the ``source_specs`` table."""

    @staticmethod
    def insert(
        conn: sqlite3.Connection,
        source_id: str,
        spec: SourceSpec,
        *,
        created_at: datetime,
    ) -> SourceSpecRow:
        """Insert a versioned ``SourceSpec``; raises ``IntegrityError`` on duplicate version."""
        spec_row = SourceSpecRow(
            source_id=source_id,
            version=spec.version,
            spec=spec,
            created_at=created_at,
        )
        conn.execute(
            """
            INSERT INTO source_specs (source_id, version, spec_json, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                spec_row.source_id,
                spec_row.version,
                spec_row.spec.model_dump_json(),
                format_sqlite_utc(spec_row.created_at),
            ),
        )
        return spec_row

    @staticmethod
    def get(conn: sqlite3.Connection, source_id: str, version: int) -> SourceSpec | None:
        """Return the ``SourceSpec`` for ``(source_id, version)``, or ``None`` if absent."""
        row = conn.execute(
            "SELECT spec_json FROM source_specs WHERE source_id = ? AND version = ?",
            (source_id, version),
        ).fetchone()
        if row is None:
            return None
        return SourceSpec.model_validate_json(str(row["spec_json"]))

    @staticmethod
    def get_row(conn: sqlite3.Connection, source_id: str, version: int) -> SourceSpecRow | None:
        """Return the ``SourceSpecRow`` for ``(source_id, version)``, or ``None`` if absent."""
        row = conn.execute(
            """
            SELECT source_id, version, spec_json, created_at
            FROM source_specs
            WHERE source_id = ? AND version = ?
            """,
            (source_id, version),
        ).fetchone()
        return _row_to_source_spec_row(row) if row is not None else None

    @staticmethod
    def get_active(conn: sqlite3.Connection, source_id: str) -> SourceSpec | None:
        """Return the active ``SourceSpec`` matching ``sources.active_spec_version``."""
        row = conn.execute(
            """
            SELECT ss.spec_json
            FROM source_specs ss
            JOIN sources s
              ON s.source_id = ss.source_id
             AND s.active_spec_version = ss.version
            WHERE s.source_id = ?
            """,
            (source_id,),
        ).fetchone()
        if row is None:
            return None
        return SourceSpec.model_validate_json(str(row["spec_json"]))

    @staticmethod
    def list_for_source(conn: sqlite3.Connection, source_id: str) -> list[SourceSpecRow]:
        """Return all spec versions for ``source_id`` ordered by ``version ASC``."""
        rows = conn.execute(
            """
            SELECT source_id, version, spec_json, created_at
            FROM source_specs
            WHERE source_id = ?
            ORDER BY version ASC
            """,
            (source_id,),
        ).fetchall()
        return [_row_to_source_spec_row(row) for row in rows]


class SnapshotRepository:
    """Transactional CRUD repository for the ``snapshots`` table."""

    @staticmethod
    def insert(
        conn: sqlite3.Connection,
        bundle: SnapshotBundle,
        *,
        pinned: bool = False,
    ) -> SnapshotRow:
        """Insert a snapshot metadata row for ``bundle``."""
        snapshot_row = SnapshotRow(
            bundle_id=bundle.bundle_id,
            source_id=bundle.source_id,
            fetched_at=bundle.fetched_at,
            bundle=bundle,
            pinned=pinned,
        )
        conn.execute(
            """
            INSERT INTO snapshots (bundle_id, source_id, fetched_at, bundle_json, pinned)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                snapshot_row.bundle_id,
                snapshot_row.source_id,
                format_sqlite_utc(snapshot_row.fetched_at),
                snapshot_row.bundle.model_dump_json(),
                int(snapshot_row.pinned),
            ),
        )
        return snapshot_row

    @staticmethod
    def get(conn: sqlite3.Connection, bundle_id: str) -> SnapshotRow | None:
        """Return a ``SnapshotRow`` by ``bundle_id``, or ``None`` if absent."""
        row = conn.execute(
            """
            SELECT bundle_id, source_id, fetched_at, bundle_json, pinned
            FROM snapshots
            WHERE bundle_id = ?
            """,
            (bundle_id,),
        ).fetchone()
        return _row_to_snapshot(row) if row is not None else None

    @staticmethod
    def list_for_source(conn: sqlite3.Connection, source_id: str) -> list[SnapshotRow]:
        """Return snapshots for ``source_id`` ordered newest-first."""
        rows = conn.execute(
            """
            SELECT bundle_id, source_id, fetched_at, bundle_json, pinned
            FROM snapshots
            WHERE source_id = ?
            ORDER BY fetched_at DESC, bundle_id DESC
            """,
            (source_id,),
        ).fetchall()
        return [_row_to_snapshot(row) for row in rows]

    @staticmethod
    def set_pinned(conn: sqlite3.Connection, bundle_id: str, *, pinned: bool) -> bool:
        """Set or clear the ``pinned`` flag on a snapshot; return True if a row was updated."""
        cursor = conn.execute(
            "UPDATE snapshots SET pinned = ? WHERE bundle_id = ?",
            (int(pinned), bundle_id),
        )
        return cursor.rowcount > 0

    @staticmethod
    def delete(conn: sqlite3.Connection, bundle_id: str) -> bool:
        """Delete a single snapshot row by ``bundle_id``; return True if deleted."""
        cursor = conn.execute("DELETE FROM snapshots WHERE bundle_id = ?", (bundle_id,))
        return cursor.rowcount > 0

    @staticmethod
    def delete_many(conn: sqlite3.Connection, bundle_ids: Sequence[str]) -> int:
        """Delete multiple snapshot rows by ``bundle_id`` and return the total deleted count."""
        unique_ids = list(dict.fromkeys(bundle_ids))
        if not unique_ids:
            return 0
        deleted = 0
        for start in range(0, len(unique_ids), _DELETE_CHUNK_SIZE):
            chunk = unique_ids[start : start + _DELETE_CHUNK_SIZE]
            placeholders = ", ".join("?" for _ in chunk)
            cursor = conn.execute(
                f"DELETE FROM snapshots WHERE bundle_id IN ({placeholders})",
                chunk,
            )
            deleted += cursor.rowcount
        return deleted


class RecordRepository:
    """Transactional CRUD and cursor-paginated query repository for the ``records`` table."""

    @staticmethod
    def insert(conn: sqlite3.Connection, source_id: str, record: Record) -> Record:
        """Insert a single record strictly; raises ``IntegrityError`` on duplicate key."""
        conn.execute(
            """
            INSERT INTO records (source_id, record_key, data_json, status, first_seen, last_seen)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                source_id,
                record.record_key,
                _dumps_json(record.data),
                record.status,
                format_sqlite_utc(record.first_seen),
                format_sqlite_utc(record.last_seen),
            ),
        )
        return record

    @staticmethod
    def upsert_many(
        conn: sqlite3.Connection,
        source_id: str,
        records: Sequence[Record],
    ) -> int:
        """Upsert records on ``(source_id, record_key)``, preserving original ``first_seen``."""
        if not records:
            return 0
        params = [
            (
                source_id,
                record.record_key,
                _dumps_json(record.data),
                record.status,
                format_sqlite_utc(record.first_seen),
                format_sqlite_utc(record.last_seen),
            )
            for record in records
        ]
        conn.executemany(
            """
            INSERT INTO records (source_id, record_key, data_json, status, first_seen, last_seen)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (source_id, record_key) DO UPDATE SET
                data_json = excluded.data_json,
                status = excluded.status,
                first_seen = CASE
                    WHEN records.first_seen <= excluded.first_seen THEN records.first_seen
                    ELSE excluded.first_seen
                END,
                last_seen = excluded.last_seen
            """,
            params,
        )
        return len(params)

    @staticmethod
    def get(conn: sqlite3.Connection, source_id: str, record_key: str) -> Record | None:
        """Return a single record for ``(source_id, record_key)``, or ``None`` if absent."""
        row = conn.execute(
            """
            SELECT record_key, data_json, status, first_seen, last_seen
            FROM records
            WHERE source_id = ? AND record_key = ?
            """,
            (source_id, record_key),
        ).fetchone()
        return _row_to_record(row) if row is not None else None

    @staticmethod
    def list_all(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        status: RecordStatusFilter = "all",
    ) -> list[Record]:
        """Return all records for ``source_id`` ordered by ``record_key ASC``."""
        if status not in ("all", "active", "gone"):
            raise ValueError(f"Invalid record status filter: {status!r}")
        if status == "all":
            rows = conn.execute(
                """
                SELECT record_key, data_json, status, first_seen, last_seen
                FROM records
                WHERE source_id = ?
                ORDER BY record_key ASC
                """,
                (source_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT record_key, data_json, status, first_seen, last_seen
                FROM records
                WHERE source_id = ? AND status = ?
                ORDER BY record_key ASC
                """,
                (source_id, status),
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    @staticmethod
    def count_by_source(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        status: RecordStatusFilter = "all",
    ) -> int:
        """Return total record count for ``source_id`` matching ``status``."""
        if status not in ("all", "active", "gone"):
            raise ValueError(f"Invalid record status filter: {status!r}")
        if status == "all":
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM records WHERE source_id = ?",
                (source_id,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM records WHERE source_id = ? AND status = ?",
                (source_id, status),
            ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    @staticmethod
    def list_paginated(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        status: RecordStatusFilter = "all",
        limit: int = 50,
        cursor: str | None = None,
    ) -> RecordPage:
        """Return a cursor-paginated slice of records ordered by ``record_key ASC``."""
        if status not in ("all", "active", "gone"):
            raise ValueError(f"Invalid record status filter: {status!r}")
        validated_limit = _validate_positive_limit(limit)
        after_key = decode_record_cursor(cursor) if cursor is not None else None

        total_count = RecordRepository.count_by_source(conn, source_id, status=status)
        fetch_limit = validated_limit + 1

        if status == "all":
            if after_key is None:
                rows = conn.execute(
                    """
                    SELECT record_key, data_json, status, first_seen, last_seen
                    FROM records
                    WHERE source_id = ?
                    ORDER BY record_key ASC
                    LIMIT ?
                    """,
                    (source_id, fetch_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT record_key, data_json, status, first_seen, last_seen
                    FROM records
                    WHERE source_id = ? AND record_key > ?
                    ORDER BY record_key ASC
                    LIMIT ?
                    """,
                    (source_id, after_key, fetch_limit),
                ).fetchall()
        else:
            if after_key is None:
                rows = conn.execute(
                    """
                    SELECT record_key, data_json, status, first_seen, last_seen
                    FROM records
                    WHERE source_id = ? AND status = ?
                    ORDER BY record_key ASC
                    LIMIT ?
                    """,
                    (source_id, status, fetch_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT record_key, data_json, status, first_seen, last_seen
                    FROM records
                    WHERE source_id = ? AND status = ? AND record_key > ?
                    ORDER BY record_key ASC
                    LIMIT ?
                    """,
                    (source_id, status, after_key, fetch_limit),
                ).fetchall()

        has_more = len(rows) > validated_limit
        page_rows = rows[:validated_limit]
        items = [_row_to_record(row) for row in page_rows]
        next_cursor = encode_record_cursor(items[-1].record_key) if has_more and items else None
        return RecordPage(items=items, total_count=total_count, next_cursor=next_cursor)


class ChangeEventRepository:
    """Transactional CRUD and cursor-paginated query repository for ``change_events``."""

    @staticmethod
    def insert(conn: sqlite3.Connection, event: ChangeEvent) -> ChangeEvent:
        """Insert a single ``ChangeEvent`` row."""
        conn.execute(
            """
            INSERT INTO change_events (
                event_id,
                source_id,
                run_id,
                record_key,
                kind,
                changed_fields_json,
                before_json,
                after_json,
                quarantined,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.event_id,
                event.source_id,
                event.run_id,
                event.record_key,
                event.kind,
                json.dumps(event.changed_fields, ensure_ascii=False),
                _dumps_json(event.before) if event.before is not None else None,
                _dumps_json(event.after) if event.after is not None else None,
                int(event.quarantined),
                format_sqlite_utc(event.created_at),
            ),
        )
        return event

    @staticmethod
    def insert_many(conn: sqlite3.Connection, events: Sequence[ChangeEvent]) -> int:
        """Insert multiple ``ChangeEvent`` rows and return the inserted count."""
        if not events:
            return 0
        params = [
            (
                event.event_id,
                event.source_id,
                event.run_id,
                event.record_key,
                event.kind,
                json.dumps(event.changed_fields, ensure_ascii=False),
                _dumps_json(event.before) if event.before is not None else None,
                _dumps_json(event.after) if event.after is not None else None,
                int(event.quarantined),
                format_sqlite_utc(event.created_at),
            )
            for event in events
        ]
        conn.executemany(
            """
            INSERT INTO change_events (
                event_id,
                source_id,
                run_id,
                record_key,
                kind,
                changed_fields_json,
                before_json,
                after_json,
                quarantined,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            params,
        )
        return len(params)

    @staticmethod
    def get(conn: sqlite3.Connection, event_id: str) -> ChangeEvent | None:
        """Return a ``ChangeEvent`` by ``event_id``, or ``None`` if absent."""
        row = conn.execute(
            """
            SELECT event_id, source_id, run_id, record_key, kind, changed_fields_json,
                   before_json, after_json, quarantined, created_at
            FROM change_events
            WHERE event_id = ?
            """,
            (event_id,),
        ).fetchone()
        return _row_to_change_event(row) if row is not None else None

    @staticmethod
    def list_for_run(conn: sqlite3.Connection, run_id: str) -> list[ChangeEvent]:
        """Return all events emitted by ``run_id`` ordered newest-first."""
        rows = conn.execute(
            """
            SELECT event_id, source_id, run_id, record_key, kind, changed_fields_json,
                   before_json, after_json, quarantined, created_at
            FROM change_events
            WHERE run_id = ?
            ORDER BY created_at DESC, event_id DESC
            """,
            (run_id,),
        ).fetchall()
        return [_row_to_change_event(row) for row in rows]

    @staticmethod
    def count_by_source(conn: sqlite3.Connection, source_id: str) -> int:
        """Return total change event count for ``source_id``."""
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM change_events WHERE source_id = ?",
            (source_id,),
        ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    @staticmethod
    def list_paginated(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        limit: int = 50,
        cursor: str | None = None,
    ) -> ChangeEventPage:
        """Return a newest-first cursor-paginated page (``created_at DESC, event_id DESC``)."""
        validated_limit = _validate_positive_limit(limit)
        cursor_pair = decode_change_event_cursor(cursor) if cursor is not None else None

        total_count = ChangeEventRepository.count_by_source(conn, source_id)
        fetch_limit = validated_limit + 1

        if cursor_pair is None:
            rows = conn.execute(
                """
                SELECT event_id, source_id, run_id, record_key, kind, changed_fields_json,
                       before_json, after_json, quarantined, created_at
                FROM change_events
                WHERE source_id = ?
                ORDER BY created_at DESC, event_id DESC
                LIMIT ?
                """,
                (source_id, fetch_limit),
            ).fetchall()
        else:
            cursor_dt, cursor_event_id = cursor_pair
            cursor_ts_str = format_sqlite_utc(cursor_dt)
            rows = conn.execute(
                """
                SELECT event_id, source_id, run_id, record_key, kind, changed_fields_json,
                       before_json, after_json, quarantined, created_at
                FROM change_events
                WHERE source_id = ?
                  AND (created_at, event_id) < (?, ?)
                ORDER BY created_at DESC, event_id DESC
                LIMIT ?
                """,
                (source_id, cursor_ts_str, cursor_event_id, fetch_limit),
            ).fetchall()

        has_more = len(rows) > validated_limit
        page_rows = rows[:validated_limit]
        items = [_row_to_change_event(row) for row in page_rows]
        next_cursor = (
            encode_change_event_cursor(
                created_at=items[-1].created_at,
                event_id=items[-1].event_id,
            )
            if has_more and items
            else None
        )
        return ChangeEventPage(items=items, total_count=total_count, next_cursor=next_cursor)


class RunRepository:
    """Transactional CRUD and lifecycle repository for the ``runs`` table."""

    @staticmethod
    def insert(conn: sqlite3.Connection, run: RunRow) -> RunRow:
        """Insert a ``RunRow`` (either in-flight ``'running'`` or terminal)."""
        conn.execute(
            """
            INSERT INTO runs (
                run_id,
                source_id,
                spec_version,
                status,
                started_at,
                finished_at,
                duration_ms,
                records_extracted,
                changes_detected,
                llm_calls,
                total_tokens,
                health_metrics_json,
                error_message
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run.run_id,
                run.source_id,
                run.spec_version,
                run.status,
                format_sqlite_utc(run.started_at),
                format_sqlite_utc(run.finished_at) if run.finished_at is not None else None,
                run.duration_ms,
                run.records_extracted,
                run.changes_detected,
                run.llm_calls,
                run.total_tokens,
                run.health_metrics.model_dump_json() if run.health_metrics is not None else None,
                run.error_message,
            ),
        )
        return run

    @staticmethod
    def update(conn: sqlite3.Connection, run: RunRow) -> RunRow:
        """Update an existing ``runs`` row; raises ``LookupError`` if missing."""
        validated = RunRow.model_validate(run.model_dump())
        cursor = conn.execute(
            """
            UPDATE runs
            SET status = ?,
                finished_at = ?,
                duration_ms = ?,
                records_extracted = ?,
                changes_detected = ?,
                llm_calls = ?,
                total_tokens = ?,
                health_metrics_json = ?,
                error_message = ?
            WHERE run_id = ? AND source_id = ?
            """,
            (
                validated.status,
                (
                    format_sqlite_utc(validated.finished_at)
                    if validated.finished_at is not None
                    else None
                ),
                validated.duration_ms,
                validated.records_extracted,
                validated.changes_detected,
                validated.llm_calls,
                validated.total_tokens,
                (
                    validated.health_metrics.model_dump_json()
                    if validated.health_metrics is not None
                    else None
                ),
                validated.error_message,
                validated.run_id,
                validated.source_id,
            ),
        )
        if cursor.rowcount == 0:
            raise LookupError(f"Run not found: {validated.run_id}")
        return validated

    @staticmethod
    def get(conn: sqlite3.Connection, run_id: str) -> RunRow | None:
        """Return a ``RunRow`` by ``run_id``, or ``None`` if absent."""
        row = conn.execute(
            """
            SELECT run_id, source_id, spec_version, status, started_at, finished_at,
                   duration_ms, records_extracted, changes_detected, llm_calls,
                   total_tokens, health_metrics_json, error_message
            FROM runs
            WHERE run_id = ?
            """,
            (run_id,),
        ).fetchone()
        return _row_to_run(row) if row is not None else None

    @staticmethod
    def list_for_source(
        conn: sqlite3.Connection,
        source_id: str,
        *,
        limit: int = 50,
    ) -> list[RunRow]:
        """Return runs for ``source_id`` ordered newest-first (``started_at DESC, run_id DESC``)."""
        validated_limit = _validate_positive_limit(limit)
        rows = conn.execute(
            """
            SELECT run_id, source_id, spec_version, status, started_at, finished_at,
                   duration_ms, records_extracted, changes_detected, llm_calls,
                   total_tokens, health_metrics_json, error_message
            FROM runs
            WHERE source_id = ?
            ORDER BY started_at DESC, run_id DESC
            LIMIT ?
            """,
            (source_id, validated_limit),
        ).fetchall()
        return [_row_to_run(row) for row in rows]

    @staticmethod
    def latest_for_source(conn: sqlite3.Connection, source_id: str) -> RunRow | None:
        """Return the most recent ``RunRow`` for ``source_id``, or ``None`` if no runs exist."""
        row = conn.execute(
            """
            SELECT run_id, source_id, spec_version, status, started_at, finished_at,
                   duration_ms, records_extracted, changes_detected, llm_calls,
                   total_tokens, health_metrics_json, error_message
            FROM runs
            WHERE source_id = ?
            ORDER BY started_at DESC, run_id DESC
            LIMIT 1
            """,
            (source_id,),
        ).fetchone()
        return _row_to_run(row) if row is not None else None

    @staticmethod
    def recent_healthy_record_counts(
        conn: sqlite3.Connection,
        source_id: str,
        limit: int = 10,
    ) -> list[int]:
        """Return ``records_extracted`` for recent ``status='ok'`` runs of ``source_id``."""
        validated_limit = _validate_positive_limit(limit)
        rows = conn.execute(
            """
            SELECT records_extracted
            FROM runs
            WHERE source_id = ? AND status = 'ok'
            ORDER BY started_at DESC, run_id DESC
            LIMIT ?
            """,
            (source_id, validated_limit),
        ).fetchall()
        return [int(row["records_extracted"]) for row in rows]

    @staticmethod
    def sweep_stale_running(
        conn: sqlite3.Connection,
        finished_at: datetime,
        *,
        error_message: str = DEFAULT_STALE_RUN_ERROR_MESSAGE,
    ) -> int:
        """Transition leftover ``status='running'`` rows to ``'interrupted'``; return count."""
        finished_utc = validate_utc_datetime(finished_at)
        resolved_error = _require_non_blank(error_message, "error_message")

        stale_rows = conn.execute(
            "SELECT run_id, started_at FROM runs WHERE status = 'running'"
        ).fetchall()
        if not stale_rows:
            return 0

        updated = 0
        for row in stale_rows:
            run_id = str(row["run_id"])
            started_utc = parse_sqlite_utc(str(row["started_at"]))
            effective_finished = finished_utc if finished_utc >= started_utc else started_utc
            duration_ms = (effective_finished - started_utc).total_seconds() * 1000.0
            cursor = conn.execute(
                """
                UPDATE runs
                SET status = 'interrupted',
                    finished_at = ?,
                    duration_ms = ?,
                    error_message = COALESCE(error_message, ?)
                WHERE run_id = ? AND status = 'running'
                """,
                (
                    format_sqlite_utc(effective_finished),
                    duration_ms,
                    resolved_error,
                    run_id,
                ),
            )
            updated += cursor.rowcount
        return updated


__all__ = [
    "DEFAULT_STALE_RUN_ERROR_MESSAGE",
    "ChangeEventPage",
    "ChangeEventRepository",
    "InvalidCursorError",
    "RecordPage",
    "RecordRepository",
    "RecordStatusFilter",
    "RunRepository",
    "RunRow",
    "RunRowStatus",
    "SnapshotRepository",
    "SnapshotRow",
    "SourceRepository",
    "SourceRow",
    "SourceSpecRepository",
    "SourceSpecRow",
    "decode_change_event_cursor",
    "decode_record_cursor",
    "encode_change_event_cursor",
    "encode_record_cursor",
]
