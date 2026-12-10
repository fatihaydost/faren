"""Tests for Core Contracts Group 3: ChangeEvent, HealthMetrics, and RunResult."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, get_args

import pytest
from pydantic import ValidationError

from faren.radar import (
    ChangeEvent,
    ChangeKind,
    GraduationState,
    HealthMetrics,
    HealthState,
    RunResult,
    RunStatus,
)
from faren.radar import models as radar_models
from faren.records import Record


def _sample_health_metrics(**overrides: Any) -> HealthMetrics:
    defaults: dict[str, Any] = {
        "record_count": 20,
        "rolling_median": 19.5,
        "key_overlap": 0.95,
        "required_fill_rate": 1.0,
        "dom_fingerprint": "sha256:deadbeef",
        "health_state": "healthy",
        "graduation_state": "scripted",
    }
    defaults.update(overrides)
    return HealthMetrics(**defaults)


def _sample_run_result(**overrides: Any) -> RunResult:
    started = datetime(2026, 12, 9, 18, 0, 0, tzinfo=UTC)
    finished = started + timedelta(milliseconds=425)
    defaults: dict[str, Any] = {
        "run_id": "run_01JEXAMPLE00000000000001",
        "source_id": "src_01JEXAMPLE00000000000001",
        "spec_version": 2,
        "status": "ok",
        "started_at": started,
        "finished_at": finished,
        "duration_ms": 425.0,
        "records_extracted": 20,
        "changes_detected": 2,
        "llm_calls": 0,
        "total_tokens": 0,
        "health_metrics": _sample_health_metrics(),
        "error_message": None,
    }
    defaults.update(overrides)
    return RunResult(**defaults)


def test_change_event_changed_kind_requires_changed_fields_and_round_trips() -> None:
    assert get_args(ChangeKind) == ("new", "changed", "gone", "bulk_summary", "incident")

    now = datetime(2026, 12, 9, 18, 5, 0, tzinfo=UTC)

    changed_event = ChangeEvent(
        event_id="evt_01JEXAMPLE00000000000001",
        source_id="src_scholarships",
        run_id="run_01JEXAMPLE00000000000001",
        record_key="KBU\x1fmerit-2026",
        kind="changed",
        changed_fields=["deadline", "amount"],
        before={"deadline": "2026-12-20", "amount": 5000},
        after={"deadline": "2026-12-31", "amount": 6000},
        quarantined=True,
        created_at=now,
    )
    assert ChangeEvent.model_validate_json(changed_event.model_dump_json()) == changed_event

    # "new", "gone", and "bulk_summary" work with empty changed_fields by default.
    new_event = ChangeEvent(
        event_id="evt_01JEXAMPLE00000000000002",
        source_id="src_scholarships",
        run_id="run_01JEXAMPLE00000000000001",
        record_key="KBU\x1fnew-2026",
        kind="new",
        after={"title": "New Grant"},
        created_at=now,
    )
    assert new_event.changed_fields == []
    assert new_event.before is None
    assert new_event.quarantined is False
    assert ChangeEvent.model_validate_json(new_event.model_dump_json()) == new_event

    gone_event = ChangeEvent(
        event_id="evt_01JEXAMPLE00000000000003",
        source_id="src_scholarships",
        run_id="run_01JEXAMPLE00000000000001",
        record_key="KBU\x1fold-2025",
        kind="gone",
        before={"title": "Closed Grant"},
        created_at=now,
    )
    assert gone_event.after is None
    assert ChangeEvent.model_validate_json(gone_event.model_dump_json()) == gone_event

    bulk_event = ChangeEvent(
        event_id="evt_01JEXAMPLE00000000000004",
        source_id="src_catalog",
        run_id="run_01JEXAMPLE00000000000002",
        record_key=None,
        kind="bulk_summary",
        after={"added": 40, "gone": 38},
        created_at=now,
    )
    assert bulk_event.record_key is None
    assert ChangeEvent.model_validate_json(bulk_event.model_dump_json()) == bulk_event

    # kind == "changed" rejects missing or empty changed_fields.
    with pytest.raises(ValidationError, match="changed_fields"):
        ChangeEvent(
            event_id="evt_bad_1",
            source_id="src_1",
            run_id="run_1",
            record_key="rec_1",
            kind="changed",
            changed_fields=[],
            created_at=now,
        )
    with pytest.raises(ValidationError, match="changed_fields"):
        ChangeEvent(
            event_id="evt_bad_2",
            source_id="src_1",
            run_id="run_1",
            record_key="rec_1",
            kind="changed",
            created_at=now,
        )

    # Blank or duplicate entries in changed_fields are rejected.
    for bad_fields in ([""], ["   "], ["price", "price"]):
        with pytest.raises(ValidationError):
            ChangeEvent(
                event_id="evt_bad_3",
                source_id="src_1",
                run_id="run_1",
                record_key="rec_1",
                kind="changed",
                changed_fields=bad_fields,
                created_at=now,
            )

    # Record-level kinds require a non-empty record_key; blank IDs/keys are rejected.
    for record_kind in ("new", "changed", "gone"):
        with pytest.raises(ValidationError, match="record_key"):
            ChangeEvent.model_validate(
                {
                    "event_id": "evt_bad_key",
                    "source_id": "src_1",
                    "run_id": "run_1",
                    "record_key": None,
                    "kind": record_kind,
                    "changed_fields": ["title"] if record_kind == "changed" else [],
                    "created_at": now,
                }
            )

    for field_name in ("event_id", "source_id", "run_id", "record_key"):
        payload: dict[str, Any] = {
            "event_id": "evt_1",
            "source_id": "src_1",
            "run_id": "run_1",
            "record_key": "rec_1",
            "kind": "new",
            "created_at": now,
        }
        payload[field_name] = "   "
        with pytest.raises(ValidationError):
            ChangeEvent.model_validate(payload)

    # Unknown kind and extra fields are forbidden.
    with pytest.raises(ValidationError):
        ChangeEvent.model_validate(
            {
                "event_id": "evt_1",
                "source_id": "src_1",
                "run_id": "run_1",
                "record_key": "rec_1",
                "kind": "deleted",
                "created_at": now,
            }
        )
    with pytest.raises(ValidationError):
        ChangeEvent.model_validate(
            {
                "event_id": "evt_1",
                "source_id": "src_1",
                "run_id": "run_1",
                "record_key": "rec_1",
                "kind": "new",
                "created_at": now,
                "unexpected": True,
            }
        )


def test_health_metrics_rejects_out_of_bounds_overlap_and_fill_rate() -> None:
    # Exact enum literals per spec §3.6 (including HealthState "probation" per C2).
    assert get_args(GraduationState) == ("exploring", "probation", "scripted")
    assert get_args(HealthState) == (
        "healthy",
        "suspect",
        "confirmed_drift",
        "repairing",
        "probation",
        "needs_attention",
    )

    # Cold-start defaults and boundary values are accepted.
    cold_start = HealthMetrics(record_count=0, required_fill_rate=0.0)
    assert cold_start.rolling_median is None
    assert cold_start.key_overlap is None
    assert cold_start.dom_fingerprint is None
    assert cold_start.health_state == "healthy"
    assert cold_start.graduation_state == "exploring"
    assert HealthMetrics.model_validate_json(cold_start.model_dump_json()) == cold_start

    upper_bounds = HealthMetrics(
        record_count=150,
        rolling_median=0.0,
        key_overlap=1.0,
        required_fill_rate=1.0,
        dom_fingerprint="dom:v1",
        health_state="probation",
        graduation_state="probation",
    )
    assert HealthMetrics.model_validate_json(upper_bounds.model_dump_json()) == upper_bounds

    # Every HealthState and GraduationState literal validates cleanly.
    for state in get_args(HealthState):
        metrics = _sample_health_metrics(health_state=state)
        assert metrics.health_state == state
    for grad in get_args(GraduationState):
        metrics = _sample_health_metrics(graduation_state=grad)
        assert metrics.graduation_state == grad

    # Out-of-bounds key_overlap, required_fill_rate, record_count, and rolling_median fail.
    with pytest.raises(ValidationError):
        _sample_health_metrics(key_overlap=1.2)
    with pytest.raises(ValidationError):
        _sample_health_metrics(key_overlap=-0.01)
    with pytest.raises(ValidationError):
        _sample_health_metrics(required_fill_rate=-0.1)
    with pytest.raises(ValidationError):
        _sample_health_metrics(required_fill_rate=1.01)
    with pytest.raises(ValidationError):
        _sample_health_metrics(record_count=-1)
    with pytest.raises(ValidationError):
        _sample_health_metrics(rolling_median=-0.5)

    # Booleans and non-finite floats (NaN/Inf) are rejected in all numeric fields.
    numeric_fields = ("record_count", "rolling_median", "key_overlap", "required_fill_rate")
    bad_numeric_values: list[Any] = [True, False, math.nan, math.inf, -math.inf, "NaN", "Infinity"]
    for field_name in numeric_fields:
        for bad_val in bad_numeric_values:
            with pytest.raises(ValidationError):
                _sample_health_metrics(**{field_name: bad_val})

    # Blank dom_fingerprint, unknown states, and extra fields are forbidden.
    for bad_fp in ("", "   "):
        with pytest.raises(ValidationError):
            _sample_health_metrics(dom_fingerprint=bad_fp)
    with pytest.raises(ValidationError):
        _sample_health_metrics(health_state="broken")
    with pytest.raises(ValidationError):
        _sample_health_metrics(graduation_state="assisted")
    with pytest.raises(ValidationError):
        HealthMetrics.model_validate(
            {
                "record_count": 5,
                "required_fill_rate": 0.9,
                "extra_metric": 123,
            }
        )


def test_run_result_rejects_finished_before_started_and_negative_tokens() -> None:
    assert get_args(RunStatus) == (
        "ok",
        "fetch_error",
        "extract_error",
        "quarantined",
        "needs_attention",
        "interrupted",
        "sandbox_unavailable",
    )

    t0 = datetime(2026, 12, 9, 18, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(seconds=1)
    naive_t0 = datetime(2026, 12, 9, 18, 0, 0)
    naive_t1 = datetime(2026, 12, 9, 18, 0, 5)
    plus_three_t0 = datetime(2026, 12, 9, 21, 0, 0, tzinfo=timezone(timedelta(hours=3)))
    plus_three_t1 = datetime(2026, 12, 9, 21, 0, 5, tzinfo=timezone(timedelta(hours=3)))

    # Equal timestamps (0 ms run) and offset-aware timestamps (normalized to UTC) are valid.
    instant_run = _sample_run_result(started_at=t0, finished_at=t0, duration_ms=0.0)
    assert instant_run.finished_at == instant_run.started_at
    offset_run = _sample_run_result(started_at=plus_three_t0, finished_at=plus_three_t1)
    assert offset_run.started_at == t0
    assert offset_run.started_at.tzinfo is UTC
    assert offset_run.finished_at == t0 + timedelta(seconds=5)
    assert offset_run.finished_at.tzinfo is UTC

    # All RunStatus literals are accepted.
    for status in get_args(RunStatus):
        result = _sample_run_result(status=status)
        assert result.status == status

    # finished_at < started_at is rejected.
    with pytest.raises(ValidationError, match="finished_at"):
        _sample_run_result(started_at=t1, finished_at=t0)

    # Naive timestamps (paired or mixed) raise ValidationError.
    with pytest.raises(ValidationError, match="timezone-aware"):
        _sample_run_result(started_at=naive_t0, finished_at=naive_t1)
    with pytest.raises(ValidationError, match="timezone-aware"):
        _sample_run_result(started_at=t0, finished_at=naive_t1)
    with pytest.raises(ValidationError, match="timezone-aware"):
        _sample_run_result(started_at=naive_t0, finished_at=t1)

    # Negative counters, spec_version < 1, and negative duration_ms are rejected.
    with pytest.raises(ValidationError):
        _sample_run_result(total_tokens=-1)
    with pytest.raises(ValidationError):
        _sample_run_result(llm_calls=-1)
    with pytest.raises(ValidationError):
        _sample_run_result(records_extracted=-1)
    with pytest.raises(ValidationError):
        _sample_run_result(changes_detected=-1)
    with pytest.raises(ValidationError):
        _sample_run_result(duration_ms=-0.1)
    with pytest.raises(ValidationError):
        _sample_run_result(spec_version=0)
    with pytest.raises(ValidationError):
        _sample_run_result(spec_version=-2)

    # Booleans and non-finite floats are rejected in all numeric fields.
    numeric_fields = (
        "spec_version",
        "duration_ms",
        "records_extracted",
        "changes_detected",
        "llm_calls",
        "total_tokens",
    )
    bad_numeric_values: list[Any] = [True, False, math.nan, math.inf, -math.inf, "NaN", "-Infinity"]
    for field_name in numeric_fields:
        for bad_val in bad_numeric_values:
            with pytest.raises(ValidationError):
                _sample_run_result(**{field_name: bad_val})

    # Blank identifiers, blank error_message, invalid status, and extra fields are rejected.
    for blank_field in ("run_id", "source_id", "error_message"):
        with pytest.raises(ValidationError):
            _sample_run_result(**{blank_field: "   "})
    with pytest.raises(ValidationError):
        _sample_run_result(status="partial_error")
    with pytest.raises(ValidationError):
        raw = _sample_run_result().model_dump()
        raw["extra_field"] = "forbidden"
        RunResult.model_validate(raw)


def test_run_result_json_round_trip() -> None:
    # Public package re-exports match faren.radar.models identically.
    assert ChangeEvent is radar_models.ChangeEvent
    assert HealthMetrics is radar_models.HealthMetrics
    assert RunResult is radar_models.RunResult

    probation_run = _sample_run_result(
        spec_version=3,
        status="quarantined",
        duration_ms=1284.5,
        records_extracted=42,
        changes_detected=35,
        llm_calls=1,
        total_tokens=612,
        health_metrics=HealthMetrics(
            record_count=42,
            rolling_median=40.0,
            key_overlap=0.15,
            required_fill_rate=0.95,
            dom_fingerprint="sha256:abcdef0123456789",
            health_state="probation",
            graduation_state="probation",
        ),
        error_message=None,
    )
    json_payload = probation_run.model_dump_json()
    restored = RunResult.model_validate_json(json_payload)
    assert restored == probation_run
    assert restored.health_metrics is not None
    assert restored.health_metrics.health_state == "probation"
    assert restored.health_metrics.graduation_state == "probation"

    # Fetch-error run without health_metrics also round-trips cleanly.
    fetch_err = _sample_run_result(
        status="fetch_error",
        duration_ms=5012.25,
        records_extracted=0,
        changes_detected=0,
        llm_calls=0,
        total_tokens=0,
        health_metrics=None,
        error_message="HTTP 429 Too Many Requests from upstream",
    )
    assert RunResult.model_validate_json(fetch_err.model_dump_json()) == fetch_err


def test_change_event_incident_and_run_result_interrupted_and_utc() -> None:
    plus_three = datetime(2026, 12, 9, 21, 0, 0, tzinfo=timezone(timedelta(hours=3)))
    expected_utc = datetime(2026, 12, 9, 18, 0, 0, tzinfo=UTC)

    incident_event = ChangeEvent(
        event_id="evt_01JEXAMPLE00000000000099",
        source_id="src_scholarships",
        run_id="run_01JEXAMPLE00000000000099",
        record_key=None,
        kind="incident",
        after={"reason": "key_drift_confirmed"},
        quarantined=True,
        created_at=plus_three,
    )
    assert incident_event.kind == "incident"
    assert incident_event.record_key is None
    assert incident_event.quarantined is True
    assert incident_event.created_at == expected_utc
    assert incident_event.created_at.tzinfo is UTC
    assert ChangeEvent.model_validate_json(incident_event.model_dump_json()) == incident_event

    interrupted_run = _sample_run_result(
        status="interrupted",
        started_at=plus_three,
        finished_at=plus_three + timedelta(seconds=2),
        error_message="Process terminated mid-run",
    )
    assert interrupted_run.status == "interrupted"
    assert interrupted_run.started_at == expected_utc
    assert interrupted_run.started_at.tzinfo is UTC
    assert interrupted_run.finished_at == expected_utc + timedelta(seconds=2)
    assert interrupted_run.finished_at.tzinfo is UTC
    assert RunResult.model_validate_json(interrupted_run.model_dump_json()) == interrupted_run

    # Record, ChangeEvent, and RunResult all reject naive datetimes.
    naive_dt = datetime(2026, 12, 9, 18, 0, 0)
    with pytest.raises(ValidationError, match="timezone-aware"):
        Record(
            record_key="rec_1",
            data={"id": "rec_1"},
            first_seen=naive_dt,
            last_seen=expected_utc,
        )
    with pytest.raises(ValidationError, match="timezone-aware"):
        ChangeEvent(
            event_id="evt_naive",
            source_id="src_1",
            run_id="run_1",
            record_key=None,
            kind="incident",
            quarantined=True,
            created_at=naive_dt,
        )
    with pytest.raises(ValidationError, match="timezone-aware"):
        ChangeEvent.model_validate(
            {
                "event_id": "evt_naive_str",
                "source_id": "src_1",
                "run_id": "run_1",
                "record_key": None,
                "kind": "incident",
                "quarantined": True,
                "created_at": "2026-12-09T18:00:00",
            }
        )
    with pytest.raises(ValidationError, match="timezone-aware"):
        _sample_run_result(started_at=naive_dt, finished_at=expected_utc)
