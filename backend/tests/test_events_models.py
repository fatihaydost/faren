"""Tests for Core Contracts Group 4: Versioned SSEEvent Envelope & Monotonic Sortable ULID."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, get_args

import pytest
from pydantic import ValidationError

from faren.api import (
    CROCKFORD_BASE32_ALPHABET,
    MAX_ULID_TIMESTAMP_MS,
    HeartbeatPayload,
    MonotonicULIDGenerator,
    SSEEvent,
    SSEEventType,
    is_valid_ulid,
    make_heartbeat_event,
    new_ulid,
)
from faren.api import events_models as events_models_module

EXPECTED_SSE_EVENT_TYPES: tuple[str, ...] = (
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


def test_make_heartbeat_event_matches_spec_v1_2_envelope() -> None:
    # Default wall-clock heartbeat event.
    live_evt = make_heartbeat_event(1)
    assert live_evt.v == 1
    assert is_valid_ulid(live_evt.event_id)
    assert live_evt.ts.tzinfo is not None
    assert live_evt.radar_id is None
    assert live_evt.source_id is None
    assert live_evt.run_id is None
    assert live_evt.type == "system.heartbeat"

    parsed_live_payload = HeartbeatPayload.model_validate(live_evt.payload)
    assert parsed_live_payload.seq == 1
    assert parsed_live_payload.server_time == live_evt.ts
    assert SSEEvent.model_validate_json(live_evt.model_dump_json()) == live_evt

    # Fixed UTC timestamp and same-millisecond monotonic heartbeat IDs.
    fixed_ts = datetime(2026, 12, 9, 17, 0, 0, 123_000, tzinfo=UTC)
    hb1 = make_heartbeat_event(1, now=fixed_ts)
    hb2 = make_heartbeat_event(2, now=fixed_ts)
    assert hb1.ts == fixed_ts
    assert hb2.ts == fixed_ts
    assert hb1.event_id < hb2.event_id
    assert hb1.event_id[:10] == hb2.event_id[:10]
    assert HeartbeatPayload.model_validate(hb1.payload) == HeartbeatPayload(
        seq=1, server_time=fixed_ts
    )
    assert HeartbeatPayload.model_validate(hb2.payload) == HeartbeatPayload(
        seq=2, server_time=fixed_ts
    )
    assert SSEEvent.model_validate_json(hb1.model_dump_json()) == hb1

    # Non-UTC offset and naive datetime normalize to UTC cleanly.
    plus_three = datetime(2026, 12, 9, 20, 0, 0, tzinfo=timezone(timedelta(hours=3)))
    hb_tz = make_heartbeat_event(3, now=plus_three)
    assert hb_tz.ts == datetime(2026, 12, 9, 17, 0, 0, tzinfo=UTC)
    assert hb_tz.ts.tzinfo == UTC

    naive_dt = datetime(2026, 12, 9, 17, 0, 0)
    hb_naive = make_heartbeat_event(4, now=naive_dt)
    assert hb_naive.ts == datetime(2026, 12, 9, 17, 0, 0, tzinfo=UTC)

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

    # Manually built heartbeat with Python datetime payload normalizes to JSON-safe ISO-8601.
    manual_hb = SSEEvent(
        event_id=new_ulid(10_000),
        ts=fixed_ts,
        type="system.heartbeat",
        payload={"seq": 5, "server_time": fixed_ts},
    )
    assert isinstance(manual_hb.payload["server_time"], str)
    assert SSEEvent.model_validate_json(manual_hb.model_dump_json()) == manual_hb

    # system.heartbeat forbids non-None radar_id, source_id, or run_id.
    valid_payload: dict[str, Any] = {"seq": 1, "server_time": fixed_ts.isoformat()}
    for ctx_field in ("radar_id", "source_id", "run_id"):
        with pytest.raises(ValidationError, match="system.heartbeat"):
            SSEEvent.model_validate(
                {
                    "v": 1,
                    "event_id": new_ulid(10_000),
                    "ts": fixed_ts,
                    ctx_field: "ctx_1",
                    "type": "system.heartbeat",
                    "payload": valid_payload,
                }
            )

    # system.heartbeat rejects invalid HeartbeatPayload bodies.
    bad_heartbeat_payloads: list[dict[str, Any]] = [
        {},
        {"seq": 1},
        {"server_time": fixed_ts.isoformat()},
        {"seq": 0, "server_time": fixed_ts.isoformat()},
        {"seq": True, "server_time": fixed_ts.isoformat()},
        {"seq": 1, "server_time": "not-a-timestamp"},
        {"seq": 1, "server_time": fixed_ts.isoformat(), "unexpected": 123},
    ]
    for bad_payload in bad_heartbeat_payloads:
        with pytest.raises(ValidationError):
            SSEEvent(
                event_id=new_ulid(10_001),
                ts=fixed_ts,
                type="system.heartbeat",
                payload=bad_payload,
            )


def test_sse_event_rejects_unknown_type_and_wrong_version() -> None:
    assert get_args(SSEEventType) == EXPECTED_SSE_EVENT_TYPES

    ts = datetime(2026, 12, 9, 17, 30, 0, tzinfo=UTC)
    valid_id = new_ulid(20_000)

    # Wrong version (including bool True, which equals 1 in Python!).
    for bad_v in (0, 2, "1", True, False):
        with pytest.raises(ValidationError):
            SSEEvent.model_validate(
                {
                    "v": bad_v,
                    "event_id": valid_id,
                    "ts": ts,
                    "radar_id": "rad_1",
                    "type": "run.started",
                    "payload": {},
                }
            )
    with pytest.raises(ValidationError):
        SSEEvent.model_validate_json(
            f'{{"v": true, "event_id": "{valid_id}", "ts": "2026-12-09T17:30:00Z", '
            f'"radar_id": "rad_1", "type": "run.started", "payload": {{}}}}'
        )

    # Unknown event type.
    with pytest.raises(ValidationError):
        SSEEvent.model_validate(
            {
                "v": 1,
                "event_id": valid_id,
                "ts": ts,
                "radar_id": "rad_1",
                "type": "unknown.event",
                "payload": {},
            }
        )

    # Extra top-level fields forbidden.
    with pytest.raises(ValidationError):
        SSEEvent.model_validate(
            {
                "v": 1,
                "event_id": valid_id,
                "ts": ts,
                "radar_id": "rad_1",
                "type": "run.started",
                "payload": {},
                "extra_field": "forbidden",
            }
        )

    # Invalid event_id rejected: empty, non-ULID, lowercase, excluded chars, overflow, newline.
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
            SSEEvent(
                event_id=bad_event_id,
                ts=ts,
                radar_id="rad_1",
                type="run.started",
                payload={},
            )

    # Whitespace-only context IDs are rejected.
    for blank_field in ("radar_id", "source_id", "run_id"):
        data: dict[str, Any] = {
            "event_id": valid_id,
            "ts": ts,
            "radar_id": "rad_1",
            "source_id": "src_1",
            "run_id": "run_1",
            "type": "run.started",
            "payload": {},
        }
        data[blank_field] = "   "
        with pytest.raises(ValidationError):
            SSEEvent.model_validate(data)


def test_sse_event_non_heartbeat_requires_radar_or_source_context_and_round_trips() -> None:
    # Public package re-exports match faren.api.events_models identically.
    assert SSEEvent is events_models_module.SSEEvent
    assert HeartbeatPayload is events_models_module.HeartbeatPayload
    assert MonotonicULIDGenerator is events_models_module.MonotonicULIDGenerator
    assert new_ulid is events_models_module.new_ulid
    assert make_heartbeat_event is events_models_module.make_heartbeat_event

    ts = datetime(2026, 12, 9, 17, 45, 0, tzinfo=UTC)

    # Every non-heartbeat event type round-trips cleanly through JSON.
    non_heartbeat_types = [t for t in get_args(SSEEventType) if t != "system.heartbeat"]
    assert len(non_heartbeat_types) == 10
    for idx, evt_type in enumerate(non_heartbeat_types):
        event = SSEEvent(
            event_id=new_ulid(30_000 + idx),
            ts=ts,
            radar_id="rad_scholarships",
            source_id="src_kbu_grants",
            run_id="run_01JEXAMPLE00000000000001",
            type=evt_type,
            payload={"step": idx, "ok": True, "nested": {"count": 3}},
        )
        assert event.v == 1
        dumped = event.model_dump_json()
        restored = SSEEvent.model_validate_json(dumped)
        assert restored == event

    # Only radar_id (no source_id / run_id) is valid.
    radar_only = SSEEvent(
        event_id=new_ulid(40_000),
        ts=ts,
        radar_id="rad_scholarships",
        type="analyst.completed",
        payload={"summary": "2 new grants"},
    )
    assert radar_only.source_id is None
    assert radar_only.run_id is None
    assert SSEEvent.model_validate_json(radar_only.model_dump_json()) == radar_only

    # Only source_id (no radar_id / run_id) is valid.
    source_only = SSEEvent(
        event_id=new_ulid(40_001),
        ts=ts,
        source_id="src_kbu_grants",
        type="fetch.completed",
        payload={"tier": 1, "status_code": 200},
    )
    assert source_only.radar_id is None
    assert source_only.run_id is None
    assert SSEEvent.model_validate_json(source_only.model_dump_json()) == source_only

    # Non-heartbeat events missing both radar_id and source_id are rejected (even if run_id is set).
    for run_id_val in (None, "run_orphan_1"):
        with pytest.raises(ValidationError, match="radar_id or source_id"):
            SSEEvent(
                event_id=new_ulid(40_002),
                ts=ts,
                radar_id=None,
                source_id=None,
                run_id=run_id_val,
                type="run.finished",
                payload={"status": "ok"},
            )

    # OpenAPI-compatible JSON schemas emit cleanly for Task 14 openapi-typescript codegen.
    sse_schema = SSEEvent.model_json_schema()
    assert sse_schema["additionalProperties"] is False
    assert set(sse_schema["properties"].keys()) == {
        "v",
        "event_id",
        "ts",
        "radar_id",
        "source_id",
        "run_id",
        "type",
        "payload",
    }
    assert set(sse_schema["required"]) == {"event_id", "ts", "type", "payload"}
    assert sse_schema["properties"]["type"]["enum"] == list(EXPECTED_SSE_EVENT_TYPES)
    assert sse_schema["properties"]["event_id"]["minLength"] == 26
    assert sse_schema["properties"]["event_id"]["maxLength"] == 26
    assert "pattern" in sse_schema["properties"]["event_id"]

    hb_schema = HeartbeatPayload.model_json_schema()
    assert hb_schema["additionalProperties"] is False
    assert set(hb_schema["properties"].keys()) == {"seq", "server_time"}
    assert set(hb_schema["required"]) == {"seq", "server_time"}
    assert hb_schema["properties"]["seq"]["minimum"] == 1
