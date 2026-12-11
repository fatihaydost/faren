"""Tests for Core Contracts Group 3: ChangeEvent, HealthMetrics, and RunResult."""

from __future__ import annotations

import asyncio
import math
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, get_args

import pytest
from pydantic import ValidationError

from faren.radar import (
    MAX_ANALYST_ITEMS_FOR_LLM,
    MAX_FETCH_BACKOFF_EXP,
    MAX_SCHEDULE_INTERVAL_S,
    MIN_SCHEDULE_INTERVAL_S,
    AlertLink,
    AlertSeverity,
    BriefStatus,
    ChangeEvent,
    ChangeKind,
    FeedbackRecord,
    FeedbackVote,
    GraduationState,
    HealthMetrics,
    HealthState,
    ItemScore,
    RadarBrief,
    RunResult,
    RunStatus,
    RunTriggerKind,
    ScheduledRunExecutor,
    WebAlert,
    compute_next_run_at,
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


def test_m3_constants_literals_and_compute_next_run_at_backoff() -> None:
    assert MAX_FETCH_BACKOFF_EXP == 5
    assert MIN_SCHEDULE_INTERVAL_S == 60
    assert MAX_SCHEDULE_INTERVAL_S == 86_400
    assert MAX_ANALYST_ITEMS_FOR_LLM == 15

    assert get_args(AlertSeverity) == ("high", "medium", "low")
    assert get_args(BriefStatus) == ("pending", "ok", "fallback_host")
    assert get_args(FeedbackVote) == ("up", "down")
    assert get_args(RunTriggerKind) == ("manual", "scheduled")

    # Public package re-exports match faren.radar.models identically.
    assert AlertLink is radar_models.AlertLink
    assert ItemScore is radar_models.ItemScore
    assert RadarBrief is radar_models.RadarBrief
    assert WebAlert is radar_models.WebAlert
    assert FeedbackRecord is radar_models.FeedbackRecord
    assert ScheduledRunExecutor is radar_models.ScheduledRunExecutor
    assert compute_next_run_at is radar_models.compute_next_run_at

    base_utc = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
    plus_three = datetime(2026, 12, 11, 13, 0, 0, tzinfo=timezone(timedelta(hours=3)))

    # 0 errors -> exact interval; offset-aware now normalized to UTC.
    next_0 = compute_next_run_at(plus_three, interval_s=300)
    assert next_0 == base_utc + timedelta(seconds=300)
    assert next_0.tzinfo is UTC

    # Exponential backoff curve up to exponent cap MAX_FETCH_BACKOFF_EXP = 5 (32x).
    backoff_cases = ((0, 1), (1, 2), (2, 4), (3, 8), (4, 16), (5, 32), (6, 32), (99, 32))
    for err_count, expected_mult in backoff_cases:
        computed = compute_next_run_at(
            base_utc,
            interval_s=300,
            consecutive_fetch_errors=err_count,
        )
        assert computed == base_utc + timedelta(seconds=300 * expected_mult)

    # Hard cap at MAX_SCHEDULE_INTERVAL_S = 86_400 seconds even for larger intervals.
    capped = compute_next_run_at(base_utc, interval_s=3600, consecutive_fetch_errors=5)
    assert capped == base_utc + timedelta(seconds=86_400)

    # Jitter adds cleanly on top of capped backoff.
    with_jitter = compute_next_run_at(
        base_utc,
        interval_s=60,
        consecutive_fetch_errors=1,
        jitter_s=4.5,
    )
    assert with_jitter == base_utc + timedelta(seconds=124.5)

    # Boundary intervals accepted.
    assert compute_next_run_at(base_utc, interval_s=60) == base_utc + timedelta(seconds=60)
    assert compute_next_run_at(base_utc, interval_s=86_400) == base_utc + timedelta(seconds=86_400)

    # Validation rejections: naive now, bad interval, negative errors, bad jitter, bools.
    with pytest.raises(ValueError, match="timezone-aware"):
        compute_next_run_at(datetime(2026, 12, 11, 10, 0, 0), interval_s=300)
    for bad_interval in (0, 59, 86_401, -60, True, False, 300.0):
        with pytest.raises(ValueError):
            compute_next_run_at(base_utc, interval_s=bad_interval)  # type: ignore[arg-type]
    for bad_errors in (-1, True, False, 1.5):
        with pytest.raises(ValueError):
            compute_next_run_at(
                base_utc,
                interval_s=300,
                consecutive_fetch_errors=bad_errors,  # type: ignore[arg-type]
            )
    for bad_jitter in (-0.1, math.nan, math.inf, -math.inf, True, False):
        with pytest.raises(ValueError):
            compute_next_run_at(base_utc, interval_s=300, jitter_s=bad_jitter)


def test_scheduled_run_executor_protocol_runtime_checkable() -> None:
    class _ValidExecutor:
        def __init__(self) -> None:
            self._locks: dict[str, asyncio.Lock] = {}

        def get_source_lock(self, source_id: str) -> asyncio.Lock:
            return self._locks.setdefault(source_id, asyncio.Lock())

        async def run_source(
            self,
            source_id: str,
            *,
            trigger: RunTriggerKind = "manual",
            defer_analyst_dispatch: bool = False,
        ) -> RunResult:
            return _sample_run_result(source_id=source_id)

    class _IncompleteExecutor:
        def get_source_lock(self, source_id: str) -> asyncio.Lock:
            return asyncio.Lock()

    executor = _ValidExecutor()
    assert isinstance(executor, ScheduledRunExecutor)
    assert not isinstance(_IncompleteExecutor(), ScheduledRunExecutor)


def test_m3_domain_models_alert_link_item_score_brief_alert_feedback() -> None:
    now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
    plus_three = datetime(2026, 12, 11, 15, 0, 0, tzinfo=timezone(timedelta(hours=3)))
    naive = datetime(2026, 12, 11, 12, 0, 0)

    # 1. AlertLink: valid http/https, frozen, extra forbid, strict URL & single-line label <= 160.
    link = AlertLink(
        label="  Yüksek Lisans Bursu  ",
        url="https://example.edu.tr/burs/1",
        source_id="src_1",
        record_key="rec_1",
    )
    assert link.label == "Yüksek Lisans Bursu"
    assert AlertLink.model_validate_json(link.model_dump_json()) == link
    with pytest.raises(ValidationError):
        link.label = "changed"  # type: ignore[misc]

    for bad_url in (
        "javascript:alert(1)",
        "JAVASCRIPT:void(0)",
        "data:text/html,<script>alert(1)</script>",
        "ftp://example.com/a",
        "mailto:test@example.com",
        "/relative/path",
        "//evil.example/path",
        "https://example.com/with space",
        "https://example.com/\nnewline",
        "   ",
        "",
    ):
        with pytest.raises(ValidationError):
            AlertLink(label="İlan", url=bad_url, source_id="src_1", record_key="rec_1")

    for bad_label in ("", "   ", "satır1\nsatır2", "ctrl\x00char", "a" * 161):
        with pytest.raises(ValidationError):
            AlertLink(
                label=bad_label,
                url="https://example.edu.tr/burs/1",
                source_id="src_1",
                record_key="rec_1",
            )
    with pytest.raises(ValidationError):
        AlertLink.model_validate(
            {
                "label": "İlan",
                "url": "https://example.edu.tr/burs/1",
                "source_id": "src_1",
                "record_key": "rec_1",
                "extra": "nope",
            }
        )

    # 2. ItemScore: finite score in [0, 1], non-bool, optional url, single-line title/reason.
    item = ItemScore(
        source_id="src_1",
        record_key="rec_1",
        event_id="evt_1",
        title="Bahar Dönemi Bursu",
        priority="high",
        score=0.92,
        reason="Son başvuru tarihi öne çekildi.",
        url="https://example.edu.tr/burs/1",
    )
    assert ItemScore.model_validate_json(item.model_dump_json()) == item
    with pytest.raises(ValidationError):
        item.score = 0.5  # type: ignore[misc]

    for bad_score in (-0.01, 1.01, math.nan, math.inf, -math.inf, True, False):
        with pytest.raises(ValidationError):
            ItemScore(
                source_id="src_1",
                record_key="rec_1",
                title="Burs",
                priority="medium",
                score=bad_score,
                reason="Güncellendi",
            )
    with pytest.raises(ValidationError):
        ItemScore(
            source_id="src_1",
            record_key="rec_1",
            title="Burs",
            priority="medium",
            score=0.5,
            reason="Güncellendi",
            url="javascript:alert(1)",
        )
    with pytest.raises(ValidationError):
        ItemScore(
            source_id="src_1",
            record_key="rec_1",
            title="Burs\nAlt Satır",
            priority="medium",
            score=0.5,
            reason="Güncellendi",
        )
    with pytest.raises(ValidationError):
        ItemScore(
            source_id="src_1",
            record_key="rec_1",
            title="Burs",
            priority="medium",
            score=0.5,
            reason="Satır 1\nSatır 2",
        )

    # 3. RadarBrief: requires radar_id/source_id; pending allows empty text, ok requires non-blank.
    pending_brief = RadarBrief(
        brief_id="brf_pending",
        radar_id=None,
        source_id="src_1",
        run_id="run_1",
        headline="",
        summary="",
        items=[],
        source_ids=["src_1"],
        change_event_ids=["evt_1"],
        analyst_model=None,
        llm_calls=0,
        total_tokens=0,
        status="pending",
        created_at=plus_three,
    )
    assert pending_brief.created_at == now
    assert pending_brief.created_at.tzinfo is UTC

    ok_brief = RadarBrief(
        brief_id="brf_ok",
        radar_id="rad_1",
        source_id=None,
        run_id=None,
        headline="Burs Radarı: 1 yeni kayıt",
        summary="Bahar Dönemi Bursu eklendi.",
        items=[item],
        source_ids=["src_1"],
        change_event_ids=["evt_1"],
        analyst_model="openrouter/free-model:free",
        llm_calls=1,
        total_tokens=420,
        status="ok",
        created_at=now,
    )
    assert RadarBrief.model_validate_json(ok_brief.model_dump_json()) == ok_brief

    with pytest.raises(ValidationError, match="radar_id or source_id"):
        RadarBrief(
            brief_id="brf_bad",
            radar_id=None,
            source_id=None,
            run_id=None,
            headline="Başlık",
            summary="Özet",
            items=[],
            source_ids=[],
            change_event_ids=[],
            analyst_model=None,
            llm_calls=0,
            total_tokens=0,
            status="fallback_host",
            created_at=now,
        )
    with pytest.raises(ValidationError):
        RadarBrief(
            brief_id="brf_bad_hl",
            radar_id="rad_1",
            source_id=None,
            run_id=None,
            headline="   ",
            summary="Özet",
            items=[],
            source_ids=[],
            change_event_ids=[],
            analyst_model=None,
            llm_calls=0,
            total_tokens=0,
            status="ok",
            created_at=now,
        )
    with pytest.raises(ValidationError):
        RadarBrief(
            brief_id="brf_bad_bool",
            radar_id="rad_1",
            source_id=None,
            run_id=None,
            headline="Başlık",
            summary="Özet",
            items=[],
            source_ids=[],
            change_event_ids=[],
            analyst_model=None,
            llm_calls=True,
            total_tokens=0,
            status="ok",
            created_at=now,
        )

    # 4. WebAlert: requires radar_id/source_id, validates links, probation_badge & UTC timestamps.
    alert = WebAlert(
        alert_id="alt_1",
        brief_id="brf_ok",
        radar_id="rad_1",
        source_id="src_1",
        run_id="run_1",
        severity="high",
        title="Burs Radarı: 1 yeni kayıt",
        body="Bahar Dönemi Bursu eklendi.",
        links=[link],
        probation_badge="Doğrulama 1/2",
        read_at=None,
        created_at=plus_three,
    )
    assert alert.created_at == now
    assert WebAlert.model_validate_json(alert.model_dump_json()) == alert
    with pytest.raises(ValidationError, match="radar_id or source_id"):
        WebAlert(
            alert_id="alt_bad",
            brief_id="brf_ok",
            radar_id=None,
            source_id=None,
            run_id=None,
            severity="medium",
            title="Başlık",
            body="Metin",
            links=[],
            created_at=now,
        )
    with pytest.raises(ValidationError, match="timezone-aware"):
        WebAlert(
            alert_id="alt_naive",
            brief_id="brf_ok",
            radar_id="rad_1",
            source_id=None,
            run_id=None,
            severity="low",
            title="Başlık",
            body="Metin",
            links=[],
            created_at=naive,
        )

    # 5. FeedbackRecord: validates vote, note <= 280 single-line, updated_at >= created_at.
    fb = FeedbackRecord(
        feedback_id="fb_1",
        source_id="src_1",
        record_key="rec_1",
        event_id="evt_1",
        brief_id="brf_ok",
        vote="up",
        note="  Tam aradığım burs  ",
        created_at=now,
        updated_at=now + timedelta(seconds=10),
    )
    assert fb.note == "Tam aradığım burs"
    assert FeedbackRecord.model_validate_json(fb.model_dump_json()) == fb

    fb_blank_note = FeedbackRecord(
        feedback_id="fb_2",
        source_id="src_1",
        record_key="rec_1",
        event_id=None,
        brief_id=None,
        vote="down",
        note="   ",
        created_at=now,
        updated_at=now,
    )
    assert fb_blank_note.note is None

    with pytest.raises(ValidationError):
        FeedbackRecord(
            feedback_id="fb_bad_ts",
            source_id="src_1",
            record_key="rec_1",
            event_id=None,
            brief_id=None,
            vote="up",
            note=None,
            created_at=now,
            updated_at=now - timedelta(seconds=1),
        )
    with pytest.raises(ValidationError):
        FeedbackRecord(
            feedback_id="fb_bad_note",
            source_id="src_1",
            record_key="rec_1",
            event_id=None,
            brief_id=None,
            vote="up",
            note="a" * 281,
            created_at=now,
            updated_at=now,
        )
    with pytest.raises(ValidationError):
        FeedbackRecord(
            feedback_id="fb_multiline_note",
            source_id="src_1",
            record_key="rec_1",
            event_id=None,
            brief_id=None,
            vote="down",
            note="satır 1\nsatır 2",
            created_at=now,
            updated_at=now,
        )
