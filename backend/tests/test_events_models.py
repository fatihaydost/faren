"""Tests for domain faren.events discriminated SSE union, ULID helpers, and M1 API DTOs."""

from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

import faren.events as events_module
from faren.api import (
    CROCKFORD_BASE32_ALPHABET,
    MAX_ULID_TIMESTAMP_MS,
    MonotonicULIDGenerator,
    is_valid_ulid,
    new_ulid,
)
from faren.api import (
    HeartbeatPayload as ApiHeartbeatPayload,
)
from faren.api import (
    SSEEvent as ApiSSEEvent,
)
from faren.api import (
    SSEEventType as ApiSSEEventType,
)
from faren.api import events_models as events_models_module
from faren.api import (
    make_heartbeat_event as api_make_heartbeat_event,
)
from faren.api.app import HealthResponse as AppHealthResponse
from faren.api.dto import (
    ChangeEventDTO,
    ChangeEventsListResponse,
    HealthResponse,
    RecordDTO,
    RecordsListResponse,
    RunRowStatus,
    RunTriggerRequest,
    RunTriggerResponse,
    SourceDetailDTO,
    SourceSummaryDTO,
)
from faren.events import (
    AnalystCompletedEvent,
    AnalystCompletedPayload,
    DiffComputedEvent,
    DiffComputedPayload,
    EventPublisher,
    ExploreSessionState,
    ExploreUpdatedEvent,
    ExploreUpdatedPayload,
    ExtractCompletedEvent,
    ExtractCompletedPayload,
    FetchCompletedEvent,
    FetchCompletedPayload,
    GraduationChangedEvent,
    GraduationChangedPayload,
    HealthChangedEvent,
    HealthChangedPayload,
    HeartbeatPayload,
    RepairCompletedEvent,
    RepairCompletedPayload,
    RepairStartedEvent,
    RepairStartedPayload,
    RunFinishedEvent,
    RunFinishedPayload,
    RunStartedEvent,
    RunStartedPayload,
    RunTriggerKind,
    SSEEvent,
    SSEEventType,
    SystemHeartbeatEvent,
    make_analyst_completed_event,
    make_diff_computed_event,
    make_explore_updated_event,
    make_extract_completed_event,
    make_fetch_completed_event,
    make_graduation_changed_event,
    make_health_changed_event,
    make_heartbeat_event,
    make_repair_completed_event,
    make_repair_started_event,
    make_run_finished_event,
    make_run_started_event,
    parse_sse_event,
)
from faren.radar.models import RunStatus
from faren.records.models import FieldDef, RecordSchema
from faren.storage.repositories import ExploreSessionState as RepoExploreSessionState

EXPECTED_SSE_EVENT_TYPES: tuple[str, ...] = (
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
)


def test_ulid_is_26_char_crockford_and_lexicographically_time_sortable() -> None:
    assert CROCKFORD_BASE32_ALPHABET == "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    assert len(CROCKFORD_BASE32_ALPHABET) == 32
    for excluded in ("I", "L", "O", "U"):
        assert excluded not in CROCKFORD_BASE32_ALPHABET

    # Wall-clock or max-timestamp ULIDs must not poison explicit historical timestamps.
    wall_ulid = new_ulid()
    max_ulid = new_ulid(MAX_ULID_TIMESTAMP_MS)
    zero_ulid = new_ulid(0)

    assert len(wall_ulid) == 26
    assert is_valid_ulid(wall_ulid)
    assert max_ulid.startswith("7ZZZZZZZZZ")
    assert zero_ulid.startswith("0000000000")

    u_1000 = new_ulid(1000)
    u_1001 = new_ulid(1001)
    assert len(u_1000) == 26
    assert len(u_1001) == 26
    assert all(ch in CROCKFORD_BASE32_ALPHABET for ch in u_1000)
    assert all(ch in CROCKFORD_BASE32_ALPHABET for ch in u_1001)
    assert is_valid_ulid(u_1000)
    assert is_valid_ulid(u_1001)
    assert u_1000 < u_1001

    # Official ULID spec test vector: 1469918176385 ms -> "01ARYZ6S41".
    spec_vec = new_ulid(1_469_918_176_385)
    assert spec_vec[:10] == "01ARYZ6S41"
    assert is_valid_ulid(spec_vec)

    # Boundary and type validation for now_ms.
    with pytest.raises(ValueError, match="now_ms"):
        new_ulid(-1)
    with pytest.raises(ValueError, match="now_ms"):
        new_ulid(MAX_ULID_TIMESTAMP_MS + 1)
    with pytest.raises(TypeError):
        new_ulid(True)
    with pytest.raises(TypeError):
        new_ulid(False)

    # is_valid_ulid rejects malformed, lowercase, excluded-char, overflow, and newline strings.
    invalid_ulids = [
        "",
        "   ",
        "01ARYZ6S41",  # too short
        "01ARYZ6S4100000000000000000",  # 27 chars
        "01aryz6s410000000000000000",  # lowercase breaks lexicographical sort
        "01ARYZ6S4I0000000000000000",  # excluded char I
        "01ARYZ6S4L0000000000000000",  # excluded char L
        "01ARYZ6S4O0000000000000000",  # excluded char O
        "01ARYZ6S4U0000000000000000",  # excluded char U
        "80000000000000000000000000",  # first char > '7' overflows 128-bit ULID
        "01ARYZ6S410000000000000000\n",  # trailing newline
    ]
    for bad in invalid_ulids:
        assert not is_valid_ulid(bad), f"Expected {bad!r} to be rejected as invalid ULID"


def test_ulid_monotonic_within_same_millisecond() -> None:
    fixed_ms = 1_700_000_000_000
    same_ms_ids = [new_ulid(fixed_ms) for _ in range(1000)]

    assert len(same_ms_ids) == 1000
    prefix = same_ms_ids[0][:10]
    for ulid in same_ms_ids:
        assert len(ulid) == 26
        assert is_valid_ulid(ulid)
        assert ulid[:10] == prefix

    for idx in range(len(same_ms_ids) - 1):
        assert same_ms_ids[idx] < same_ms_ids[idx + 1]

    # Rapid wall-clock calls also remain strictly increasing.
    wall_ids = [new_ulid() for _ in range(200)]
    for idx in range(len(wall_ids) - 1):
        assert wall_ids[idx] < wall_ids[idx + 1]

    # Backwards clock skew clamps to last_ms and increments random payload.
    ticks = iter([2000, 2000, 1995, 2001])
    skew_gen = MonotonicULIDGenerator(clock_ms=lambda: next(ticks))
    skew_ids = [skew_gen.generate() for _ in range(4)]
    assert skew_ids[0][:10] == skew_ids[1][:10] == skew_ids[2][:10]
    assert skew_ids[3][:10] > skew_ids[2][:10]
    assert skew_ids[0] < skew_ids[1] < skew_ids[2] < skew_ids[3]

    # 80-bit random overflow raises OverflowError without corrupting next millisecond.
    overflow_gen = MonotonicULIDGenerator(rand_bytes=lambda n: b"\xff" * n)
    at_max_rand = overflow_gen.generate(5000)
    assert at_max_rand.endswith("ZZZZZZZZZZZZZZZZ")
    with pytest.raises(OverflowError):
        overflow_gen.generate(5000)
    next_ms_id = overflow_gen.generate(5001)
    assert next_ms_id > at_max_rand

    # Thread-safe concurrent generation at the exact same millisecond produces unique valid ULIDs.
    shared_gen = MonotonicULIDGenerator()

    def _batch() -> list[str]:
        return [shared_gen.generate(999_999) for _ in range(250)]

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(_batch) for _ in range(4)]
        concurrent_ids = [uid for fut in futures for uid in fut.result()]
    assert len(concurrent_ids) == 1000
    assert len(set(concurrent_ids)) == 1000
    assert all(is_valid_ulid(uid) for uid in concurrent_ids)


def test_sse_event_discriminated_union_validates_per_type_payload_and_utc_ts() -> None:
    # Domain layering: faren.events must NEVER import from faren.api.
    events_path = Path(events_module.__file__ or "")
    tree = ast.parse(events_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("faren.api")
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            assert not node.module.startswith("faren.api")

    # Re-exports in faren.api and faren.api.events_models point to identical domain objects.
    assert SSEEvent is events_models_module.SSEEvent
    assert ApiSSEEvent is SSEEvent
    assert SSEEventType is events_models_module.SSEEventType
    assert ApiSSEEventType is SSEEventType
    assert HeartbeatPayload is events_models_module.HeartbeatPayload
    assert ApiHeartbeatPayload is HeartbeatPayload
    assert make_heartbeat_event is events_models_module.make_heartbeat_event
    assert api_make_heartbeat_event is make_heartbeat_event
    assert EventPublisher is events_models_module.EventPublisher
    assert parse_sse_event is events_models_module.parse_sse_event
    assert AnalystCompletedEvent is events_models_module.AnalystCompletedEvent
    assert AnalystCompletedPayload is events_models_module.AnalystCompletedPayload
    assert make_analyst_completed_event is events_models_module.make_analyst_completed_event
    assert RunTriggerKind is events_models_module.RunTriggerKind
    assert get_args(RunTriggerKind) == ("manual", "scheduled")
    assert get_args(SSEEventType) == EXPECTED_SSE_EVENT_TYPES
    assert get_args(ExploreSessionState) == get_args(RepoExploreSessionState)

    ts = datetime(2026, 12, 9, 17, 0, 0, 123_000, tzinfo=UTC)
    plus_three = datetime(2026, 12, 9, 20, 0, 0, 123_000, tzinfo=timezone(timedelta(hours=3)))

    built_events: list[tuple[SSEEvent, type[BaseModel]]] = [
        (make_heartbeat_event(1, now=plus_three), SystemHeartbeatEvent),
        (
            make_run_started_event("src_1", "run_1", spec_version=2, radar_id="rad_1", now=ts),
            RunStartedEvent,
        ),
        (
            make_fetch_completed_event(
                "src_1",
                "run_1",
                bundle_id="bnd_1",
                document_count=3,
                status="ok",
                now=ts,
            ),
            FetchCompletedEvent,
        ),
        (
            make_extract_completed_event(
                "src_1",
                "run_1",
                status="ok",
                record_count=12,
                fill_rate=0.95,
                now=ts,
            ),
            ExtractCompletedEvent,
        ),
        (
            make_diff_computed_event(
                "src_1",
                "run_1",
                baseline=False,
                new_count=2,
                changed_count=1,
                gone_count=0,
                bulk_summary=False,
                quarantined=False,
                now=ts,
            ),
            DiffComputedEvent,
        ),
        (
            make_health_changed_event(
                "src_1",
                "run_1",
                previous_state="healthy",
                new_state="suspect",
                reason="record count dropped below minimum",
                consecutive_suspect_runs=1,
                now=ts,
            ),
            HealthChangedEvent,
        ),
        (
            make_explore_updated_event(
                "src_1",
                session_id="exp_1",
                state="awaiting_approval",
                turns_used=3,
                total_tokens=4200,
                preview_record_count=6,
                now=ts,
            ),
            ExploreUpdatedEvent,
        ),
        (
            make_graduation_changed_event(
                "src_1",
                previous_state="probation",
                new_state="scripted",
                probation_verified_runs=2,
                probation_required_runs=2,
                reason="probation_graduated (2/2)",
                run_id="run_1",
                now=ts,
            ),
            GraduationChangedEvent,
        ),
        (
            make_repair_started_event(
                "src_1",
                attempt_id="rpr_1",
                attempt_number=1,
                trigger_reason="extract_error",
                from_spec_version=1,
                run_id="run_1",
                now=ts,
            ),
            RepairStartedEvent,
        ),
        (
            make_repair_completed_event(
                "src_1",
                attempt_id="rpr_1",
                attempt_number=1,
                status="succeeded",
                from_spec_version=1,
                to_spec_version=2,
                shadow_overlap_score=1.0,
                shadow_fill_rate=0.95,
                llm_calls=1,
                total_tokens=900,
                detail="ok",
                run_id="run_1",
                now=ts,
            ),
            RepairCompletedEvent,
        ),
        (
            make_analyst_completed_event(
                brief_id="brf_1",
                alert_id="alt_1",
                status="ok",
                headline="Burs İlanları: 2 yeni kayıt",
                item_count=2,
                llm_calls=1,
                total_tokens=450,
                radar_id="rad_1",
                source_id="src_1",
                run_id="run_1",
                now=ts,
            ),
            AnalystCompletedEvent,
        ),
        (
            make_run_finished_event(
                "src_1",
                "run_1",
                status="ok",
                records_extracted=12,
                changes_detected=3,
                health_state="healthy",
                is_stale=False,
                duration_ms=142.5,
                now=ts,
            ),
            RunFinishedEvent,
        ),
    ]

    for event, expected_cls in built_events:
        assert isinstance(event, expected_cls)
        assert event.v == 1
        assert is_valid_ulid(event.event_id)
        assert event.ts == ts
        assert event.ts.tzinfo is UTC

        # Frozen immutability on envelope and payload.
        with pytest.raises(ValidationError):
            event.v = 1  # type: ignore[misc]
        with pytest.raises(ValidationError):
            event.payload = event.payload  # type: ignore[misc]
        first_payload_field = next(iter(type(event.payload).model_fields))
        with pytest.raises(ValidationError):
            setattr(event.payload, first_payload_field, getattr(event.payload, first_payload_field))

        # JSON & dict round-trip via parse_sse_event yields exact concrete subclass.
        dumped_json = event.model_dump_json()
        from_json = parse_sse_event(dumped_json)
        assert isinstance(from_json, expected_cls)
        assert from_json == event

        from_dict = parse_sse_event(event.model_dump(mode="python"))
        assert isinstance(from_dict, expected_cls)
        assert from_dict == event

    # Mismatched payload for a given type raises ValidationError.
    with pytest.raises(ValidationError):
        parse_sse_event(
            {
                "v": 1,
                "event_id": new_ulid(20_000),
                "ts": ts.isoformat(),
                "source_id": "src_1",
                "run_id": "run_1",
                "type": "diff.computed",
                "payload": {"seq": 1, "server_time": ts.isoformat()},
            }
        )
    with pytest.raises(ValidationError):
        parse_sse_event(
            {
                "v": 1,
                "event_id": new_ulid(20_001),
                "ts": ts.isoformat(),
                "source_id": "src_1",
                "run_id": "run_1",
                "type": "run.started",
                "payload": {"trigger": "manual"},
            }
        )

    # Naive ts or naive HeartbeatPayload.server_time raises ValidationError
    # (and naive now raises ValueError).
    naive_dt = datetime(2026, 12, 9, 17, 0, 0)
    with pytest.raises(ValidationError):
        HeartbeatPayload(seq=1, server_time=naive_dt)
    with pytest.raises(ValidationError):
        SystemHeartbeatEvent(
            event_id=new_ulid(20_002),
            ts=naive_dt,
            payload=HeartbeatPayload(seq=1, server_time=ts),
        )
    with pytest.raises(ValidationError):
        parse_sse_event(
            {
                "v": 1,
                "event_id": new_ulid(20_003),
                "ts": "2026-12-09T17:00:00",
                "radar_id": None,
                "source_id": None,
                "run_id": None,
                "type": "system.heartbeat",
                "payload": {"seq": 1, "server_time": "2026-12-09T17:00:00Z"},
            }
        )
    with pytest.raises(ValueError, match="timezone-aware"):
        make_heartbeat_event(1, now=naive_dt)
    with pytest.raises(ValueError, match="timezone-aware"):
        make_run_started_event("src_1", "run_1", spec_version=1, now=naive_dt)

    # All 5 run-scoped M1 events REQUIRE non-blank source_id AND non-blank run_id.
    # (health.changed allows run_id=None for out-of-band transitions such as manual repair.)
    domain_samples: list[dict[str, Any]] = [
        {"type": "run.started", "payload": {"spec_version": 1, "trigger": "manual"}},
        {
            "type": "fetch.completed",
            "payload": {
                "bundle_id": None,
                "document_count": 0,
                "status": "fetch_error",
                "error_code": "timeout",
            },
        },
        {
            "type": "extract.completed",
            "payload": {"status": "ok", "record_count": 0, "fill_rate": 1.0},
        },
        {
            "type": "diff.computed",
            "payload": {
                "baseline": True,
                "new_count": 1,
                "changed_count": 0,
                "gone_count": 0,
                "bulk_summary": False,
                "quarantined": False,
            },
        },
        {
            "type": "run.finished",
            "payload": {
                "status": "interrupted",
                "records_extracted": 0,
                "changes_detected": 0,
                "health_state": "healthy",
                "is_stale": True,
                "duration_ms": 0.0,
            },
        },
    ]
    for idx, sample in enumerate(domain_samples):
        for bad_source_id, bad_run_id in (
            (None, "run_1"),
            ("src_1", None),
            ("", "run_1"),
            ("   ", "run_1"),
            ("src_1", ""),
            ("src_1", "   "),
        ):
            with pytest.raises(ValidationError):
                parse_sse_event(
                    {
                        "v": 1,
                        "event_id": new_ulid(25_000 + idx),
                        "ts": ts.isoformat(),
                        "radar_id": "rad_1",
                        "source_id": bad_source_id,
                        "run_id": bad_run_id,
                        **sample,
                    }
                )
        # Blank radar_id is rejected too, while None radar_id is accepted.
        with pytest.raises(ValidationError):
            parse_sse_event(
                {
                    "v": 1,
                    "event_id": new_ulid(26_000 + idx),
                    "ts": ts.isoformat(),
                    "radar_id": "   ",
                    "source_id": "src_1",
                    "run_id": "run_1",
                    **sample,
                }
            )

    # Booleans and non-finite floats are rejected on all numeric payload fields.
    with pytest.raises(ValidationError):
        RunStartedPayload(spec_version=True)
    with pytest.raises(ValidationError):
        RunStartedPayload(spec_version=0)
    with pytest.raises(ValidationError):
        FetchCompletedPayload(document_count=True, status="ok")
    with pytest.raises(ValidationError):
        FetchCompletedPayload(document_count=-1, status="ok")
    with pytest.raises(ValidationError):
        FetchCompletedPayload(bundle_id="   ", document_count=1, status="ok")
    with pytest.raises(ValidationError):
        FetchCompletedPayload(error_code="   ", document_count=0, status="fetch_error")
    with pytest.raises(ValidationError):
        ExtractCompletedPayload(status="ok", record_count=True, fill_rate=0.5)
    with pytest.raises(ValidationError):
        ExtractCompletedPayload(status="ok", record_count=1, fill_rate=True)
    with pytest.raises(ValidationError):
        ExtractCompletedPayload(status="ok", record_count=1, fill_rate=1.01)
    with pytest.raises(ValidationError):
        ExtractCompletedPayload(status="ok", record_count=1, fill_rate=float("nan"))
    with pytest.raises(ValidationError):
        DiffComputedPayload(
            baseline=False,
            new_count=True,
            changed_count=0,
            gone_count=0,
            bulk_summary=False,
            quarantined=False,
        )
    with pytest.raises(ValidationError):
        HealthChangedPayload(
            previous_state="healthy",
            new_state="suspect",
            reason="   ",
            consecutive_suspect_runs=1,
        )
    with pytest.raises(ValidationError):
        HealthChangedPayload(
            previous_state="healthy",
            new_state="suspect",
            reason="drop",
            consecutive_suspect_runs=True,
        )
    with pytest.raises(ValidationError):
        RunFinishedPayload(
            status="ok",
            records_extracted=True,
            changes_detected=0,
            health_state="healthy",
            is_stale=False,
            duration_ms=1.0,
        )
    with pytest.raises(ValidationError):
        RunFinishedPayload(
            status="ok",
            records_extracted=0,
            changes_detected=0,
            health_state="healthy",
            is_stale=False,
            duration_ms=float("inf"),
        )
    with pytest.raises(ValidationError):
        RunFinishedPayload(
            status="ok",
            records_extracted=0,
            changes_detected=0,
            health_state="healthy",
            is_stale=False,
            duration_ms=True,
        )


def test_make_heartbeat_event_matches_spec_v1_2_envelope() -> None:
    # Default wall-clock heartbeat event.
    live_evt = make_heartbeat_event(1)
    assert isinstance(live_evt, SystemHeartbeatEvent)
    assert live_evt.v == 1
    assert is_valid_ulid(live_evt.event_id)
    assert live_evt.ts.tzinfo is UTC
    assert live_evt.radar_id is None
    assert live_evt.source_id is None
    assert live_evt.run_id is None
    assert live_evt.type == "system.heartbeat"
    assert live_evt.payload.seq == 1
    assert live_evt.payload.server_time == live_evt.ts
    assert parse_sse_event(live_evt.model_dump_json()) == live_evt

    # Fixed UTC timestamp and same-millisecond monotonic heartbeat IDs.
    fixed_ts = datetime(2026, 12, 9, 17, 0, 0, 123_000, tzinfo=UTC)
    hb1 = make_heartbeat_event(1, now=fixed_ts)
    hb2 = make_heartbeat_event(2, now=fixed_ts)
    assert hb1.ts == fixed_ts
    assert hb2.ts == fixed_ts
    assert hb1.event_id < hb2.event_id
    assert hb1.event_id[:10] == hb2.event_id[:10]
    assert hb1.payload == HeartbeatPayload(seq=1, server_time=fixed_ts)
    assert hb2.payload == HeartbeatPayload(seq=2, server_time=fixed_ts)
    assert parse_sse_event(hb1.model_dump_json()) == hb1

    # Non-UTC offset normalizes to UTC cleanly.
    plus_three = datetime(2026, 12, 9, 20, 0, 0, tzinfo=timezone(timedelta(hours=3)))
    hb_tz = make_heartbeat_event(3, now=plus_three)
    assert hb_tz.ts == datetime(2026, 12, 9, 17, 0, 0, tzinfo=UTC)
    assert hb_tz.ts.tzinfo is UTC

    # HeartbeatPayload rejects seq < 1, booleans, and extra fields.
    for bad_seq in (0, -1, True, False):
        with pytest.raises(ValidationError):
            HeartbeatPayload(seq=bad_seq, server_time=fixed_ts)
        with pytest.raises(ValidationError):
            make_heartbeat_event(bad_seq, now=fixed_ts)

    with pytest.raises(ValidationError):
        HeartbeatPayload.model_validate({"seq": True, "server_time": fixed_ts.isoformat()})
    with pytest.raises(ValidationError):
        HeartbeatPayload.model_validate_json('{"seq": true, "server_time": "2026-12-09T17:00:00Z"}')
    with pytest.raises(ValidationError):
        HeartbeatPayload.model_validate(
            {"seq": 1, "server_time": fixed_ts.isoformat(), "extra": "nope"}
        )

    # system.heartbeat forbids non-None radar_id, source_id, or run_id.
    valid_payload: dict[str, Any] = {"seq": 1, "server_time": fixed_ts.isoformat()}
    for ctx_field in ("radar_id", "source_id", "run_id"):
        with pytest.raises(ValidationError):
            parse_sse_event(
                {
                    "v": 1,
                    "event_id": new_ulid(10_000),
                    "ts": fixed_ts.isoformat(),
                    ctx_field: "ctx_1",
                    "type": "system.heartbeat",
                    "payload": valid_payload,
                }
            )


def test_sse_event_rejects_unknown_type_wrong_version_and_invalid_ulid() -> None:
    ts = datetime(2026, 12, 9, 17, 30, 0, tzinfo=UTC)
    valid_id = new_ulid(20_000)

    # Wrong version (including bool True, which equals 1 in Python!).
    for bad_v in (0, 2, "1", True, False):
        with pytest.raises(ValidationError):
            parse_sse_event(
                {
                    "v": bad_v,
                    "event_id": valid_id,
                    "ts": ts.isoformat(),
                    "source_id": "src_1",
                    "run_id": "run_1",
                    "type": "run.started",
                    "payload": {"spec_version": 1, "trigger": "manual"},
                }
            )
    with pytest.raises(ValidationError):
        parse_sse_event(
            f'{{"v": true, "event_id": "{valid_id}", "ts": "2026-12-09T17:30:00Z", '
            f'"source_id": "src_1", "run_id": "run_1", "type": "run.started", '
            f'"payload": {{"spec_version": 1, "trigger": "manual"}}}}'
        )

    # Unknown or deferred event types are rejected.
    for unknown_type in ("unknown.event", "future.deferred"):
        with pytest.raises(ValidationError):
            parse_sse_event(
                {
                    "v": 1,
                    "event_id": valid_id,
                    "ts": ts.isoformat(),
                    "source_id": "src_1",
                    "run_id": "run_1",
                    "type": unknown_type,
                    "payload": {},
                }
            )

    # Extra top-level fields forbidden.
    with pytest.raises(ValidationError):
        parse_sse_event(
            {
                "v": 1,
                "event_id": valid_id,
                "ts": ts.isoformat(),
                "source_id": "src_1",
                "run_id": "run_1",
                "type": "run.started",
                "payload": {"spec_version": 1, "trigger": "manual"},
                "extra_field": "forbidden",
            }
        )

    # Invalid event_id rejected.
    for bad_event_id in (
        "",
        "   ",
        "evt_123",
        "01aryz6s410000000000000000",
        "01ARYZ6S4I0000000000000000",
        "80000000000000000000000000",
        f"{valid_id}\n",
    ):
        with pytest.raises(ValidationError):
            RunStartedEvent(
                event_id=bad_event_id,
                ts=ts,
                source_id="src_1",
                run_id="run_1",
                payload=RunStartedPayload(spec_version=1),
            )

    # Discriminated union schema emits oneOf + discriminator on "type".
    union_schema = TypeAdapter(SSEEvent).json_schema(mode="serialization")
    assert union_schema["discriminator"]["propertyName"] == "type"
    assert set(union_schema["discriminator"]["mapping"].keys()) == set(EXPECTED_SSE_EVENT_TYPES)
    assert len(union_schema["oneOf"]) == len(EXPECTED_SSE_EVENT_TYPES)


def test_m1_api_dtos_freeze_and_validate_contracts() -> None:
    assert AppHealthResponse is HealthResponse
    assert set(get_args(RunRowStatus)) == {"running", *get_args(RunStatus)}

    ts = datetime(2026, 12, 9, 18, 0, 0, tzinfo=UTC)
    naive = datetime(2026, 12, 9, 18, 0, 0)

    health = HealthResponse(
        version="0.1.0",
        db_journal_mode="wal",
        schema_version="0002_core_tables.sql",
    )
    assert health.status == "ok"
    assert health.dev_loopback_allow == []
    with pytest.raises(ValidationError):
        health.version = "0.2.0"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        HealthResponse.model_validate(
            {
                "status": "ok",
                "version": "0.1.0",
                "db_journal_mode": "wal",
                "schema_version": None,
                "extra": "nope",
            }
        )

    schema = RecordSchema(
        fields=[FieldDef(name="id", type="str"), FieldDef(name="title", type="str")]
    )
    summary = SourceSummaryDTO(
        source_id="src_1",
        name="Fixture Source",
        seed_url="http://127.0.0.1:8765/",
        active_spec_version=1,
        graduation_state="scripted",
        health_state="healthy",
        is_stale=False,
        baseline_established=True,
        consecutive_suspect_runs=0,
        active_record_count=5,
        last_run_at=ts,
        last_healthy_at=ts,
        last_run_status="running",
    )
    detail = SourceDetailDTO(
        **summary.model_dump(),
        record_schema=schema,
        record_key=["id"],
        last_error_message=None,
    )
    assert isinstance(detail, SourceSummaryDTO)
    assert summary.last_run_status == "running"
    assert detail.last_run_status == "running"
    with pytest.raises(ValidationError):
        SourceSummaryDTO.model_validate({**summary.model_dump(), "active_spec_version": True})
    with pytest.raises(ValidationError):
        SourceSummaryDTO.model_validate({**summary.model_dump(), "last_run_at": naive})

    rec = RecordDTO(
        record_key="item-1",
        data={"id": "item-1", "title": "Grant"},
        status="active",
        first_seen=ts,
        last_seen=ts,
    )
    rec_page = RecordsListResponse(
        source_id="src_1",
        is_stale=True,
        records=[rec],
        total_count=10,
        next_cursor="cur_abc",
    )
    assert rec_page.next_cursor == "cur_abc"
    with pytest.raises(ValidationError):
        RecordDTO(
            record_key="item-1",
            data={},
            status="active",
            first_seen=ts,
            last_seen=ts - timedelta(seconds=1),
        )
    with pytest.raises(ValidationError):
        RecordsListResponse(
            source_id="src_1",
            is_stale=False,
            records=[],
            total_count=True,
        )
    with pytest.raises(ValidationError):
        RecordsListResponse(
            source_id="src_1",
            is_stale=False,
            records=[],
            total_count=0,
            next_cursor="   ",
        )

    evt_dto = ChangeEventDTO(
        event_id=new_ulid(30_000),
        source_id="src_1",
        run_id="run_1",
        record_key=None,
        kind="incident",
        changed_fields=[],
        before=None,
        after=None,
        quarantined=True,
        created_at=ts,
    )
    evt_page = ChangeEventsListResponse(
        source_id="src_1",
        events=[evt_dto],
        total_count=1,
        next_cursor=None,
    )
    assert evt_page.events[0].kind == "incident"
    with pytest.raises(ValidationError):
        ChangeEventsListResponse(
            source_id="src_1",
            events=[],
            total_count=-1,
        )

    req = RunTriggerRequest()
    assert RunTriggerRequest.model_validate({}) == req
    with pytest.raises(ValidationError):
        RunTriggerRequest.model_validate({"force": True})

    resp = RunTriggerResponse(
        run_id="run_1",
        source_id="src_1",
        status="ok",
        records_extracted=5,
        changes_detected=2,
        health_state="healthy",
        is_stale=False,
        duration_ms=45.2,
    )
    assert resp.status == "ok"
    with pytest.raises(ValidationError):
        RunTriggerResponse.model_validate({**resp.model_dump(), "duration_ms": float("nan")})
    with pytest.raises(ValidationError):
        RunTriggerResponse.model_validate({**resp.model_dump(), "records_extracted": True})


def test_explore_updated_and_graduation_changed_sse_events_roundtrip() -> None:
    """M2c explore.updated and graduation.changed enforce source_id, nullable run_id, & payloads."""
    ts = datetime(2026, 12, 10, 14, 0, 0, tzinfo=UTC)
    plus_three = datetime(2026, 12, 10, 17, 0, 0, tzinfo=timezone(timedelta(hours=3)))

    # 1. explore.updated supports run_id=None (session outside a monitoring run) & all 5 states.
    for state in ("running", "awaiting_approval", "approved", "rejected", "failed"):
        failure_reason = "budget cap exceeded" if state == "failed" else None
        evt = make_explore_updated_event(
            "src_exp",
            session_id="exp_01",
            state=state,
            turns_used=4,
            total_tokens=12_345,
            preview_record_count=6 if state != "running" else 0,
            failure_reason=failure_reason,
            radar_id="rad_1",
            now=plus_three,
        )
        assert isinstance(evt, ExploreUpdatedEvent)
        assert evt.type == "explore.updated"
        assert evt.source_id == "src_exp"
        assert evt.run_id is None
        assert evt.radar_id == "rad_1"
        assert evt.ts == ts
        assert evt.ts.tzinfo is UTC
        assert evt.payload.state == state
        assert evt.payload.failure_reason == failure_reason
        assert parse_sse_event(evt.model_dump_json()) == evt
        assert parse_sse_event(evt.model_dump(mode="python")) == evt

    # explore.updated also accepts optional non-blank run_id and default preview_record_count=0.
    evt_with_run = make_explore_updated_event(
        "src_exp",
        session_id="exp_02",
        state="running",
        turns_used=0,
        total_tokens=0,
        run_id="run_42",
        now=ts,
    )
    assert evt_with_run.run_id == "run_42"
    assert evt_with_run.payload.preview_record_count == 0
    assert parse_sse_event(evt_with_run.model_dump_json()) == evt_with_run

    # 2. graduation.changed works both outside a run (run_id=None) and inside a run (run_id set).
    grad_approval = make_graduation_changed_event(
        "src_grad",
        previous_state="exploring",
        new_state="probation",
        probation_verified_runs=0,
        probation_required_runs=2,
        reason="preview_approved",
        now=ts,
    )
    assert isinstance(grad_approval, GraduationChangedEvent)
    assert grad_approval.type == "graduation.changed"
    assert grad_approval.source_id == "src_grad"
    assert grad_approval.run_id is None
    assert parse_sse_event(grad_approval.model_dump_json()) == grad_approval

    grad_promoted = make_graduation_changed_event(
        "src_grad",
        previous_state="probation",
        new_state="scripted",
        probation_verified_runs=2,
        probation_required_runs=2,
        reason="probation_graduated (2/2)",
        run_id="run_99",
        radar_id="rad_1",
        now=ts,
    )
    assert grad_promoted.run_id == "run_99"
    assert grad_promoted.payload == GraduationChangedPayload(
        previous_state="probation",
        new_state="scripted",
        probation_verified_runs=2,
        probation_required_runs=2,
        reason="probation_graduated (2/2)",
    )
    assert parse_sse_event(grad_promoted.model_dump_json()) == grad_promoted

    # Frozen immutability on envelopes and payloads.
    with pytest.raises(ValidationError):
        evt_with_run.source_id = "other"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        evt_with_run.payload.turns_used = 9  # type: ignore[misc]
    with pytest.raises(ValidationError):
        grad_promoted.payload.new_state = "exploring"  # type: ignore[misc]

    # Omitted run_id in JSON parses cleanly to run_id=None.
    parsed_omitted_run = parse_sse_event(
        {
            "v": 1,
            "event_id": new_ulid(40_000),
            "ts": ts.isoformat(),
            "source_id": "src_grad",
            "type": "graduation.changed",
            "payload": {
                "previous_state": "probation",
                "new_state": "exploring",
                "probation_verified_runs": 0,
                "probation_required_runs": 2,
                "reason": "canary_mismatch: overlap 20% < 60%",
            },
        }
    )
    assert isinstance(parsed_omitted_run, GraduationChangedEvent)
    assert parsed_omitted_run.run_id is None

    # Blank/missing source_id and blank run_id are rejected on both event types.
    for sample in (
        {
            "type": "explore.updated",
            "payload": {
                "session_id": "exp_1",
                "state": "running",
                "turns_used": 1,
                "total_tokens": 100,
                "preview_record_count": 0,
            },
        },
        {
            "type": "graduation.changed",
            "payload": {
                "previous_state": "probation",
                "new_state": "probation",
                "probation_verified_runs": 1,
                "probation_required_runs": 2,
                "reason": "probation_verified (1/2)",
            },
        },
    ):
        for bad_source_id in (None, "", "   "):
            with pytest.raises(ValidationError):
                parse_sse_event(
                    {
                        "v": 1,
                        "event_id": new_ulid(41_000),
                        "ts": ts.isoformat(),
                        "source_id": bad_source_id,
                        "run_id": None,
                        **sample,
                    }
                )
        for bad_run_id in ("", "   "):
            with pytest.raises(ValidationError):
                parse_sse_event(
                    {
                        "v": 1,
                        "event_id": new_ulid(41_001),
                        "ts": ts.isoformat(),
                        "source_id": "src_1",
                        "run_id": bad_run_id,
                        **sample,
                    }
                )

    # Payload validation: bools, negative ints, blank strings, extra fields, naive timestamps.
    with pytest.raises(ValidationError):
        ExploreUpdatedPayload(session_id="   ", state="running", turns_used=0, total_tokens=0)
    with pytest.raises(ValidationError):
        ExploreUpdatedPayload(session_id="exp_1", state="running", turns_used=True, total_tokens=0)
    with pytest.raises(ValidationError):
        ExploreUpdatedPayload(session_id="exp_1", state="running", turns_used=-1, total_tokens=0)
    with pytest.raises(ValidationError):
        ExploreUpdatedPayload(session_id="exp_1", state="running", turns_used=0, total_tokens=False)
    with pytest.raises(ValidationError):
        ExploreUpdatedPayload(
            session_id="exp_1",
            state="running",
            turns_used=0,
            total_tokens=0,
            preview_record_count=True,
        )
    with pytest.raises(ValidationError):
        ExploreUpdatedPayload(
            session_id="exp_1",
            state="failed",
            turns_used=1,
            total_tokens=10,
            failure_reason="   ",
        )
    with pytest.raises(ValidationError):
        ExploreUpdatedPayload.model_validate(
            {
                "session_id": "exp_1",
                "state": "running",
                "turns_used": 0,
                "total_tokens": 0,
                "extra_key": "nope",
            }
        )

    with pytest.raises(ValidationError):
        GraduationChangedPayload(
            previous_state="probation",
            new_state="scripted",
            probation_verified_runs=True,
            probation_required_runs=2,
            reason="ok",
        )
    with pytest.raises(ValidationError):
        GraduationChangedPayload(
            previous_state="probation",
            new_state="scripted",
            probation_verified_runs=-1,
            probation_required_runs=2,
            reason="ok",
        )
    with pytest.raises(ValidationError):
        GraduationChangedPayload(
            previous_state="probation",
            new_state="scripted",
            probation_verified_runs=0,
            probation_required_runs=0,
            reason="ok",
        )
    with pytest.raises(ValidationError):
        GraduationChangedPayload(
            previous_state="probation",
            new_state="scripted",
            probation_verified_runs=0,
            probation_required_runs=True,
            reason="ok",
        )
    with pytest.raises(ValidationError):
        GraduationChangedPayload(
            previous_state="probation",
            new_state="scripted",
            probation_verified_runs=2,
            probation_required_runs=2,
            reason="   ",
        )
    with pytest.raises(ValidationError):
        GraduationChangedPayload.model_validate(
            {
                "previous_state": "probation",
                "new_state": "scripted",
                "probation_verified_runs": 2,
                "probation_required_runs": 2,
                "reason": "ok",
                "extra_key": "nope",
            }
        )

    # Naive now raises ValueError on both factories.
    naive_dt = datetime(2026, 12, 10, 14, 0, 0)
    with pytest.raises(ValueError, match="timezone-aware"):
        make_explore_updated_event(
            "src_1",
            session_id="exp_1",
            state="running",
            turns_used=0,
            total_tokens=0,
            now=naive_dt,
        )
    with pytest.raises(ValueError, match="timezone-aware"):
        make_graduation_changed_event(
            "src_1",
            previous_state="exploring",
            new_state="probation",
            probation_verified_runs=0,
            probation_required_runs=2,
            reason="approved",
            now=naive_dt,
        )


def test_analyst_completed_and_scheduled_run_started_sse_events() -> None:
    """M3 analyst.completed and scheduled run.started validate scope, payloads, & round-trip."""
    ts = datetime(2026, 12, 11, 14, 0, 0, tzinfo=UTC)
    plus_three = datetime(2026, 12, 11, 17, 0, 0, tzinfo=timezone(timedelta(hours=3)))

    # 1. RunStartedPayload accepts trigger="scheduled" alongside trigger="manual".
    sched_started = make_run_started_event(
        "src_1",
        "run_sched_1",
        spec_version=1,
        trigger="scheduled",
        radar_id="rad_1",
        now=plus_three,
    )
    assert sched_started.payload.trigger == "scheduled"
    assert sched_started.radar_id == "rad_1"
    assert sched_started.ts == ts
    assert parse_sse_event(sched_started.model_dump_json()) == sched_started
    with pytest.raises(ValidationError):
        RunStartedPayload.model_validate({"spec_version": 1, "trigger": "cron"})

    # 2. analyst.completed works with radar_id-only (batch), source_id-only (standalone), or both.
    radar_only = make_analyst_completed_event(
        brief_id="brf_rad",
        alert_id="alt_rad",
        status="ok",
        headline="Burs Radarı: 2 kaynakta 3 yeni kayıt",
        item_count=3,
        llm_calls=1,
        total_tokens=910,
        radar_id="rad_1",
        source_id=None,
        run_id=None,
        now=plus_three,
    )
    assert isinstance(radar_only, AnalystCompletedEvent)
    assert radar_only.type == "analyst.completed"
    assert radar_only.radar_id == "rad_1"
    assert radar_only.source_id is None
    assert radar_only.run_id is None
    assert radar_only.ts == ts
    assert parse_sse_event(radar_only.model_dump_json()) == radar_only

    source_only = make_analyst_completed_event(
        brief_id="brf_src",
        alert_id=None,
        status="fallback_host",
        headline="KBU Duyurular: 1 yeni kayıt",
        item_count=1,
        source_id="src_1",
        run_id="run_1",
        now=ts,
    )
    assert source_only.radar_id is None
    assert source_only.source_id == "src_1"
    assert source_only.payload.alert_id is None
    assert source_only.payload.status == "fallback_host"
    assert source_only.payload.llm_calls == 0
    assert source_only.payload.total_tokens == 0
    assert parse_sse_event(source_only.model_dump_json()) == source_only

    # 3. Missing BOTH radar_id and source_id is rejected.
    with pytest.raises(ValidationError, match="radar_id or source_id"):
        make_analyst_completed_event(
            brief_id="brf_orphan",
            alert_id=None,
            status="fallback_host",
            headline="Başlık",
            item_count=0,
            radar_id=None,
            source_id=None,
            run_id=None,
            now=ts,
        )

    # 4. Payload & envelope validation: blank strings, >240 headline, pending, bools, negatives.
    with pytest.raises(ValidationError):
        AnalystCompletedPayload(
            brief_id="   ",
            status="ok",
            headline="Başlık",
            item_count=1,
        )
    with pytest.raises(ValidationError):
        AnalystCompletedPayload(
            brief_id="brf_1",
            alert_id="   ",
            status="ok",
            headline="Başlık",
            item_count=1,
        )
    with pytest.raises(ValidationError):
        AnalystCompletedPayload.model_validate(
            {
                "brief_id": "brf_1",
                "status": "pending",
                "headline": "Başlık",
                "item_count": 1,
            }
        )
    with pytest.raises(ValidationError):
        AnalystCompletedPayload(
            brief_id="brf_1",
            status="ok",
            headline="   ",
            item_count=1,
        )
    with pytest.raises(ValidationError):
        AnalystCompletedPayload(
            brief_id="brf_1",
            status="ok",
            headline="a" * 241,
            item_count=1,
        )
    for bad_field in ("item_count", "llm_calls", "total_tokens"):
        for bad_val in (True, False, -1):
            kwargs: dict[str, Any] = {
                "brief_id": "brf_1",
                "status": "ok",
                "headline": "Başlık",
                "item_count": 1,
                "llm_calls": 0,
                "total_tokens": 0,
            }
            kwargs[bad_field] = bad_val
            with pytest.raises(ValidationError):
                AnalystCompletedPayload(**kwargs)

    # Blank source_id / run_id / radar_id rejected, naive now rejected.
    bad_scope_cases: tuple[tuple[str | None, str | None, str | None], ...] = (
        ("   ", "src_1", None),
        ("rad_1", "   ", None),
        ("rad_1", None, "   "),
    )
    for bad_radar_id, bad_source_id, bad_run_id in bad_scope_cases:
        with pytest.raises(ValidationError):
            make_analyst_completed_event(
                brief_id="brf_1",
                alert_id="alt_1",
                status="ok",
                headline="Başlık",
                item_count=1,
                radar_id=bad_radar_id,
                source_id=bad_source_id,
                run_id=bad_run_id,
                now=ts,
            )

    with pytest.raises(ValueError, match="timezone-aware"):
        make_analyst_completed_event(
            brief_id="brf_1",
            alert_id="alt_1",
            status="ok",
            headline="Başlık",
            item_count=1,
            radar_id="rad_1",
            now=datetime(2026, 12, 11, 14, 0, 0),
        )


def test_repair_sse_events_and_health_changed_nullable_run_id() -> None:
    ts = datetime(2026, 12, 11, 16, 0, 0, tzinfo=UTC)

    # Re-exports in faren.api.events_models are identical.
    assert RepairStartedEvent is events_models_module.RepairStartedEvent
    assert RepairStartedPayload is events_models_module.RepairStartedPayload
    assert RepairCompletedEvent is events_models_module.RepairCompletedEvent
    assert RepairCompletedPayload is events_models_module.RepairCompletedPayload
    assert make_repair_started_event is events_models_module.make_repair_started_event
    assert make_repair_completed_event is events_models_module.make_repair_completed_event

    # HealthChangedEvent permits run_id=None for out-of-band transitions (e.g., manual repair)
    # while still rejecting blank source_id or blank run_id.
    oob_health = make_health_changed_event(
        "src_1",
        None,
        previous_state="needs_attention",
        new_state="confirmed_drift",
        reason="manual_repair_triggered",
        consecutive_suspect_runs=0,
        now=ts,
    )
    assert isinstance(oob_health, HealthChangedEvent)
    assert oob_health.run_id is None
    assert parse_sse_event(oob_health.model_dump_json()) == oob_health

    with pytest.raises(ValidationError):
        make_health_changed_event(
            "   ",
            None,
            previous_state="needs_attention",
            new_state="confirmed_drift",
            reason="manual_repair_triggered",
            consecutive_suspect_runs=0,
            now=ts,
        )
    with pytest.raises(ValidationError):
        make_health_changed_event(
            "src_1",
            "   ",
            previous_state="needs_attention",
            new_state="confirmed_drift",
            reason="manual_repair_triggered",
            consecutive_suspect_runs=0,
            now=ts,
        )

    # RepairStartedEvent & RepairCompletedEvent round-trip with run_id=None and reject bad values.
    started = make_repair_started_event(
        "src_1",
        attempt_id="rpr_manual_1",
        attempt_number=1,
        trigger_reason="manual",
        from_spec_version=2,
        run_id=None,
        now=ts,
    )
    assert parse_sse_event(started.model_dump_json()) == started

    completed = make_repair_completed_event(
        "src_1",
        attempt_id="rpr_manual_1",
        attempt_number=2,
        status="exhausted",
        from_spec_version=2,
        to_spec_version=None,
        shadow_overlap_score=None,
        shadow_fill_rate=0.0,
        llm_calls=2,
        total_tokens=1800,
        detail="repair_attempts_exhausted",
        run_id=None,
        now=ts,
    )
    assert parse_sse_event(completed.model_dump_json()) == completed

    # Rejects bool / out-of-range numbers and blank IDs.
    with pytest.raises(ValidationError):
        RepairStartedPayload(
            attempt_id="rpr_1",
            attempt_number=0,
            trigger_reason="manual",
            from_spec_version=1,
        )
    with pytest.raises(ValidationError):
        RepairStartedPayload(
            attempt_id="rpr_1",
            attempt_number=True,
            trigger_reason="manual",
            from_spec_version=1,
        )
    with pytest.raises(ValidationError):
        RepairCompletedPayload(
            attempt_id="rpr_1",
            attempt_number=1,
            status="succeeded",
            from_spec_version=1,
            to_spec_version=2,
            shadow_overlap_score=1.5,
        )
    with pytest.raises(ValidationError):
        RepairCompletedPayload(
            attempt_id="   ",
            attempt_number=1,
            status="failed",
            from_spec_version=1,
            to_spec_version=None,
        )
