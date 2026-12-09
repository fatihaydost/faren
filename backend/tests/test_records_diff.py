"""Unit tests for the pure deterministic diff engine (faren.records.diff)."""

from __future__ import annotations

import ast
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from faren.ids import is_valid_ulid
from faren.records import (
    DISALLOWED_KEY_FIELD_TYPES,
    DiffOutcome,
    FieldDef,
    Record,
    RecordSchema,
    compute_record_diff,
)
from faren.records.diff import DiffOutcome as DirectDiffOutcome
from faren.records.diff import compute_record_diff as direct_compute_record_diff

DIFF_MODULE_PATH = Path(__file__).resolve().parents[1] / "faren" / "records" / "diff.py"


def _make_announcements_schema() -> RecordSchema:
    """Return a 6-field schema matching the fixture announcements source."""
    return RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=True),
            FieldDef(name="title", type="str", required=True, track_changes=True),
            FieldDef(name="deadline", type="date", required=True, track_changes=True),
            FieldDef(name="stipend", type="int", required=True, track_changes=True),
            FieldDef(name="url", type="url", required=True, track_changes=True),
            FieldDef(name="views_text", type="str", required=False, track_changes=False),
        ]
    )


def _announcement(
    rec_id: str,
    *,
    title: str | None = None,
    deadline: str = "2026-11-15",
    stipend: int = 1500,
    views_text: str | None = "100 views",
) -> tuple[str, dict[str, Any]]:
    data: dict[str, Any] = {
        "id": rec_id,
        "title": title if title is not None else f"Scholarship {rec_id}",
        "deadline": deadline,
        "stipend": stipend,
        "url": f"http://127.0.0.1:8765/announcements/{rec_id}",
    }
    if views_text is not None:
        data["views_text"] = views_text
    return rec_id, data


def test_records_package_reexports_diff_and_disallowed_key_types() -> None:
    assert DiffOutcome is DirectDiffOutcome
    assert compute_record_diff is direct_compute_record_diff
    assert DISALLOWED_KEY_FIELD_TYPES == frozenset({"float", "bool"})


def test_baseline_run_marks_active_and_emits_zero_events() -> None:
    schema = _make_announcements_schema()
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    validated = [
        _announcement("SCH-2026-03"),
        _announcement("SCH-2026-01"),
        _announcement("SCH-2026-02"),
    ]

    outcome = compute_record_diff(
        previous_records=[],
        current_validated=validated,
        schema=schema,
        source_id="src_demo",
        run_id="run_01",
        now=t0,
        baseline_established=False,
    )

    assert outcome.is_baseline is True
    assert outcome.change_events == []
    assert outcome.new_keys == []
    assert outcome.changed_keys == []
    assert outcome.gone_keys == []
    assert outcome.prior_active_count == 0
    assert outcome.churn_ratio == 0.0
    assert outcome.key_overlap is None

    # Records are sorted deterministically by record_key, marked active with t0 timestamps.
    assert [r.record_key for r in outcome.next_records] == [
        "SCH-2026-01",
        "SCH-2026-02",
        "SCH-2026-03",
    ]
    for record in outcome.next_records:
        assert record.status == "active"
        assert record.first_seen == t0
        assert record.last_seen == t0
        assert record.first_seen.tzinfo is UTC
        assert record.last_seen.tzinfo is UTC

    # DiffOutcome is frozen.
    with pytest.raises(FrozenInstanceError):
        outcome.is_baseline = False  # type: ignore[misc]


def test_empty_baseline_and_subsequent_growth_from_zero_prior_active() -> None:
    schema = _make_announcements_schema()
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)

    baseline = compute_record_diff(
        previous_records=[],
        current_validated=[],
        schema=schema,
        source_id="src_empty",
        run_id="run_01",
        now=t0,
        baseline_established=False,
    )
    assert baseline.is_baseline is True
    assert baseline.next_records == []
    assert baseline.change_events == []
    assert baseline.prior_active_count == 0
    assert baseline.churn_ratio == 0.0
    assert baseline.key_overlap is None

    # Subsequent run after an established empty baseline sees new records cleanly with no div0.
    growth = compute_record_diff(
        previous_records=baseline.next_records,
        current_validated=[_announcement("SCH-2026-02"), _announcement("SCH-2026-01")],
        schema=schema,
        source_id="src_empty",
        run_id="run_02",
        now=t1,
        baseline_established=True,
    )
    assert growth.is_baseline is False
    assert growth.prior_active_count == 0
    assert growth.churn_ratio == 0.0
    assert growth.key_overlap is None
    assert growth.new_keys == ["SCH-2026-01", "SCH-2026-02"]
    assert growth.changed_keys == []
    assert growth.gone_keys == []
    assert [e.kind for e in growth.change_events] == ["new", "new"]
    assert [e.record_key for e in growth.change_events] == ["SCH-2026-01", "SCH-2026-02"]


def test_subsequent_run_detects_new_changed_and_ignores_untracked_fields() -> None:
    schema = _make_announcements_schema()
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=2)

    v1 = [
        _announcement("SCH-2026-01", views_text="142 views"),
        _announcement("SCH-2026-02", stipend=1500, views_text="88 views"),
        _announcement("SCH-2026-03", deadline="2026-11-15", stipend=2000),
        _announcement("SCH-2026-04", deadline="2026-11-15", stipend=1200, views_text="50 views"),
    ]
    baseline = compute_record_diff(
        previous_records=[],
        current_validated=v1,
        schema=schema,
        source_id="src_demo",
        run_id="run_01",
        now=t0,
        baseline_established=False,
    )

    # SCH-2026-01: volatile views_text only -> silent update, 0 events
    # SCH-2026-02: tracked stipend + volatile views_text -> changed_fields == ["stipend"] only
    # SCH-2026-03: unchanged -> 0 events
    # SCH-2026-04: tracked deadline + title -> changed_fields sorted ["deadline", "title"]
    # SCH-2026-05: brand new -> kind="new"
    v2 = [
        _announcement("SCH-2026-05", stipend=3000),
        _announcement("SCH-2026-04", title="Updated Grant", deadline="2026-12-01", stipend=1200),
        _announcement("SCH-2026-03", deadline="2026-11-15", stipend=2000),
        _announcement("SCH-2026-02", stipend=1850, views_text="999 views"),
        _announcement("SCH-2026-01", views_text="209 views"),
    ]

    diff = compute_record_diff(
        previous_records=baseline.next_records,
        current_validated=v2,
        schema=schema,
        source_id="src_demo",
        run_id="run_02",
        now=t1,
        baseline_established=True,
    )

    assert diff.is_baseline is False
    assert diff.prior_active_count == 4
    assert diff.new_keys == ["SCH-2026-05"]
    assert diff.changed_keys == ["SCH-2026-02", "SCH-2026-04"]
    assert diff.gone_keys == []
    assert diff.churn_ratio == 0.0
    assert diff.key_overlap == 1.0

    records_by_key = {r.record_key: r for r in diff.next_records}
    assert list(records_by_key.keys()) == [
        "SCH-2026-01",
        "SCH-2026-02",
        "SCH-2026-03",
        "SCH-2026-04",
        "SCH-2026-05",
    ]
    # Volatile field updated silently on stored record while preserving first_seen.
    assert records_by_key["SCH-2026-01"].data["views_text"] == "209 views"
    assert records_by_key["SCH-2026-01"].first_seen == t0
    assert records_by_key["SCH-2026-01"].last_seen == t1
    # Stored record for SCH-2026-02 reflects both tracked and volatile updates.
    assert records_by_key["SCH-2026-02"].data["stipend"] == 1850
    assert records_by_key["SCH-2026-02"].data["views_text"] == "999 views"
    assert records_by_key["SCH-2026-02"].first_seen == t0
    assert records_by_key["SCH-2026-02"].last_seen == t1
    # Brand-new record gets first_seen == last_seen == t1.
    assert records_by_key["SCH-2026-05"].first_seen == t1
    assert records_by_key["SCH-2026-05"].last_seen == t1

    # Exactly 3 events: 2 changed + 1 new (0 for SCH-2026-01 volatile-only, 0 for unchanged).
    assert len(diff.change_events) == 3
    events_by_key = {e.record_key: e for e in diff.change_events}
    assert set(events_by_key.keys()) == {"SCH-2026-02", "SCH-2026-04", "SCH-2026-05"}

    ev_02 = events_by_key["SCH-2026-02"]
    assert ev_02.kind == "changed"
    assert ev_02.changed_fields == ["stipend"]
    assert ev_02.before is not None and ev_02.before["stipend"] == 1500
    assert ev_02.after is not None and ev_02.after["stipend"] == 1850
    assert ev_02.source_id == "src_demo"
    assert ev_02.run_id == "run_02"
    assert ev_02.quarantined is False
    assert ev_02.created_at == t1

    ev_04 = events_by_key["SCH-2026-04"]
    assert ev_04.kind == "changed"
    # Sorted alphabetically even though schema declares title before deadline.
    assert ev_04.changed_fields == ["deadline", "title"]
    assert ev_04.before is not None and ev_04.before["deadline"] == "2026-11-15"
    assert ev_04.after is not None and ev_04.after["deadline"] == "2026-12-01"

    ev_05 = events_by_key["SCH-2026-05"]
    assert ev_05.kind == "new"
    assert ev_05.changed_fields == []
    assert ev_05.before is None
    assert ev_05.after is not None and ev_05.after["stipend"] == 3000

    # Event IDs are valid strictly monotonic ULIDs in deterministic record_key order.
    event_ids = [e.event_id for e in diff.change_events]
    assert all(is_valid_ulid(eid) for eid in event_ids)
    assert event_ids == sorted(event_ids)
    assert len(set(event_ids)) == len(event_ids)
    assert [e.record_key for e in diff.change_events] == [
        "SCH-2026-02",
        "SCH-2026-04",
        "SCH-2026-05",
    ]


def test_missing_record_marked_gone_preserves_timestamps_and_silent_by_default() -> None:
    schema = _make_announcements_schema()
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)
    t2 = t0 + timedelta(hours=2)
    t3 = t0 + timedelta(hours=3)

    prior = [
        Record(
            record_key="SCH-2026-01",
            data=_announcement("SCH-2026-01")[1],
            status="active",
            first_seen=t0,
            last_seen=t1,
        ),
        Record(
            record_key="SCH-2026-02",
            data=_announcement("SCH-2026-02", stipend=1900)[1],
            status="active",
            first_seen=t0,
            last_seen=t1,
        ),
    ]

    # Default alert_on_gone=False: SCH-2026-02 becomes gone with original timestamps, 0 events.
    silent = compute_record_diff(
        previous_records=prior,
        current_validated=[_announcement("SCH-2026-01")],
        schema=schema,
        source_id="src_demo",
        run_id="run_02",
        now=t2,
        baseline_established=True,
    )
    assert silent.gone_keys == ["SCH-2026-02"]
    assert silent.new_keys == []
    assert silent.changed_keys == []
    assert silent.change_events == []
    assert silent.prior_active_count == 2
    assert silent.churn_ratio == 0.0
    assert silent.key_overlap == pytest.approx(0.5)

    silent_by_key = {r.record_key: r for r in silent.next_records}
    gone_rec = silent_by_key["SCH-2026-02"]
    assert gone_rec.status == "gone"
    assert gone_rec.first_seen == t0
    assert gone_rec.last_seen == t1
    assert gone_rec.data["stipend"] == 1900

    # alert_on_gone=True: emits exactly 1 ChangeEvent(kind="gone", before=prev, after=None).
    alerting = compute_record_diff(
        previous_records=prior,
        current_validated=[_announcement("SCH-2026-01")],
        schema=schema,
        source_id="src_demo",
        run_id="run_02",
        now=t2,
        baseline_established=True,
        alert_on_gone=True,
    )
    assert alerting.gone_keys == ["SCH-2026-02"]
    assert len(alerting.change_events) == 1
    gone_event = alerting.change_events[0]
    assert gone_event.kind == "gone"
    assert gone_event.record_key == "SCH-2026-02"
    assert gone_event.changed_fields == []
    assert gone_event.before is not None and gone_event.before["stipend"] == 1900
    assert gone_event.after is None
    assert gone_event.quarantined is False
    assert gone_event.created_at == t2

    # Subsequent run where SCH-2026-02 remains absent: stays gone, NOT in gone_keys,
    # and emits ZERO gone events even when alert_on_gone=True.
    still_gone = compute_record_diff(
        previous_records=alerting.next_records,
        current_validated=[_announcement("SCH-2026-01")],
        schema=schema,
        source_id="src_demo",
        run_id="run_03",
        now=t3,
        baseline_established=True,
        alert_on_gone=True,
    )
    assert still_gone.prior_active_count == 1
    assert still_gone.gone_keys == []
    assert still_gone.change_events == []
    assert still_gone.key_overlap == 1.0
    still_by_key = {r.record_key: r for r in still_gone.next_records}
    assert still_by_key["SCH-2026-02"].status == "gone"
    assert still_by_key["SCH-2026-02"].first_seen == t0
    assert still_by_key["SCH-2026-02"].last_seen == t1


def test_reappearing_gone_record_preserves_original_first_seen() -> None:
    schema = _make_announcements_schema()
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)
    t2 = t0 + timedelta(hours=3)

    # Run 1 (v1): SCH-2026-01 and SCH-2026-06 are active.
    r1 = compute_record_diff(
        previous_records=[],
        current_validated=[
            _announcement("SCH-2026-01"),
            _announcement("SCH-2026-06", stipend=1400),
        ],
        schema=schema,
        source_id="src_demo",
        run_id="run_01",
        now=t0,
        baseline_established=False,
    )

    # Run 2 (v2): SCH-2026-06 disappears -> status="gone", keeps first_seen=t0, last_seen=t0.
    r2 = compute_record_diff(
        previous_records=r1.next_records,
        current_validated=[_announcement("SCH-2026-01")],
        schema=schema,
        source_id="src_demo",
        run_id="run_02",
        now=t1,
        baseline_established=True,
    )
    r2_by_key = {r.record_key: r for r in r2.next_records}
    assert r2_by_key["SCH-2026-06"].status == "gone"
    assert r2_by_key["SCH-2026-06"].first_seen == t0
    assert r2_by_key["SCH-2026-06"].last_seen == t0

    # Run 3 (back to v1): SCH-2026-06 reappears -> reactivated with original first_seen=t0,
    # updated last_seen=t2, updated data, and emits single ChangeEvent(kind="new").
    r3 = compute_record_diff(
        previous_records=r2.next_records,
        current_validated=[
            _announcement("SCH-2026-01"),
            _announcement("SCH-2026-06", stipend=1600),
        ],
        schema=schema,
        source_id="src_demo",
        run_id="run_03",
        now=t2,
        baseline_established=True,
    )

    assert r3.prior_active_count == 1
    assert r3.new_keys == ["SCH-2026-06"]
    assert r3.changed_keys == []
    assert r3.gone_keys == []
    assert r3.churn_ratio == 0.0
    assert r3.key_overlap == 1.0

    r3_by_key = {r.record_key: r for r in r3.next_records}
    reappeared = r3_by_key["SCH-2026-06"]
    assert reappeared.status == "active"
    assert reappeared.first_seen == t0
    assert reappeared.last_seen == t2
    assert reappeared.data["stipend"] == 1600

    assert len(r3.change_events) == 1
    ev = r3.change_events[0]
    assert ev.kind == "new"
    assert ev.record_key == "SCH-2026-06"
    assert ev.changed_fields == []
    assert ev.before is None
    assert ev.after is not None and ev.after["stipend"] == 1600
    assert ev.created_at == t2


def test_churn_ratio_and_key_overlap_calculations() -> None:
    schema = _make_announcements_schema()
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)

    prior_six = [
        Record(
            record_key=f"SCH-2026-0{i}",
            data=_announcement(f"SCH-2026-0{i}")[1],
            status="active",
            first_seen=t0,
            last_seen=t0,
        )
        for i in range(1, 7)
    ]

    # Case 1: 6 prior active, 6 new + 6 gone -> churn_ratio == 1.0, key_overlap == 0.0
    full_churn = compute_record_diff(
        previous_records=prior_six,
        current_validated=[_announcement(f"LEGACY-0{i}") for i in range(1, 7)],
        schema=schema,
        source_id="src_demo",
        run_id="run_full_churn",
        now=t1,
        baseline_established=True,
    )
    assert full_churn.prior_active_count == 6
    assert len(full_churn.new_keys) == 6
    assert len(full_churn.gone_keys) == 6
    assert full_churn.churn_ratio == pytest.approx(1.0)
    assert full_churn.key_overlap == pytest.approx(0.0)

    # Case 2: 6 prior active, 6 new + 0 gone -> churn_ratio == 0.0, key_overlap == 1.0
    # (growth alone is NOT simultaneous new+gone)
    pure_growth = compute_record_diff(
        previous_records=prior_six,
        current_validated=[_announcement(f"SCH-2026-0{i}") for i in range(1, 7)]
        + [_announcement(f"EXTRA-0{i}") for i in range(1, 7)],
        schema=schema,
        source_id="src_demo",
        run_id="run_growth",
        now=t1,
        baseline_established=True,
    )
    assert pure_growth.prior_active_count == 6
    assert len(pure_growth.new_keys) == 6
    assert pure_growth.gone_keys == []
    assert pure_growth.churn_ratio == pytest.approx(0.0)
    assert pure_growth.key_overlap == pytest.approx(1.0)

    # Case 3: 6 prior active, 1 new + 1 gone -> churn_ratio == 1/6, key_overlap == 5/6
    normal_v2 = compute_record_diff(
        previous_records=prior_six,
        current_validated=[_announcement(f"SCH-2026-0{i}") for i in range(1, 6)]
        + [_announcement("SCH-2026-07")],
        schema=schema,
        source_id="src_demo",
        run_id="run_v2",
        now=t1,
        baseline_established=True,
    )
    assert normal_v2.prior_active_count == 6
    assert normal_v2.new_keys == ["SCH-2026-07"]
    assert normal_v2.gone_keys == ["SCH-2026-06"]
    assert normal_v2.churn_ratio == pytest.approx(1 / 6)
    assert normal_v2.key_overlap == pytest.approx(5 / 6)

    # Case 4: 6 prior active, 0 new + 6 gone -> churn_ratio == 0.0, key_overlap == 0.0
    all_gone = compute_record_diff(
        previous_records=prior_six,
        current_validated=[],
        schema=schema,
        source_id="src_demo",
        run_id="run_empty",
        now=t1,
        baseline_established=True,
    )
    assert all_gone.prior_active_count == 6
    assert all_gone.new_keys == []
    assert len(all_gone.gone_keys) == 6
    assert all_gone.churn_ratio == pytest.approx(0.0)
    assert all_gone.key_overlap == pytest.approx(0.0)


def test_tracked_field_comparison_handles_optional_none_and_bool_int_equality_trap() -> None:
    schema = RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=True),
            FieldDef(name="flag_or_num", type="int", required=False, track_changes=True),
            FieldDef(name="score", type="float", required=False, track_changes=True),
            FieldDef(name="note", type="str", required=False, track_changes=True),
        ]
    )
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)

    prior = [
        # Missing optional field vs explicit None -> equal (no change)
        Record(
            record_key="R-1",
            data={"id": "R-1", "score": 10},
            status="active",
            first_seen=t0,
            last_seen=t0,
        ),
        # int 1 vs bool True -> MUST be detected as changed (avoid Python 1 == True trap)
        Record(
            record_key="R-2",
            data={"id": "R-2", "flag_or_num": 1},
            status="active",
            first_seen=t0,
            last_seen=t0,
        ),
        # int 0 vs bool False -> MUST be detected as changed (avoid Python 0 == False trap)
        Record(
            record_key="R-3",
            data={"id": "R-3", "flag_or_num": 0},
            status="active",
            first_seen=t0,
            last_seen=t0,
        ),
        # Optional field transitioning from None to string -> changed
        Record(
            record_key="R-4",
            data={"id": "R-4", "note": None},
            status="active",
            first_seen=t0,
            last_seen=t0,
        ),
        # Nested structure bool/int trap inside untyped extra payload
        Record(
            record_key="R-5",
            data={"id": "R-5", "note": [{"k": 1}]},
            status="active",
            first_seen=t0,
            last_seen=t0,
        ),
        Record(
            record_key="R-6",
            data={"id": "R-6", "note": {"a": 1, "b": [0, 2]}},
            status="active",
            first_seen=t0,
            last_seen=t0,
        ),
    ]

    current: list[tuple[str, dict[str, Any]]] = [
        ("R-1", {"id": "R-1", "score": 10.0, "note": None}),
        ("R-2", {"id": "R-2", "flag_or_num": True}),
        ("R-3", {"id": "R-3", "flag_or_num": False}),
        ("R-4", {"id": "R-4", "note": "added"}),
        ("R-5", {"id": "R-5", "note": [{"k": True}]}),
        ("R-6", {"id": "R-6", "note": {"a": 1, "b": [0, 2]}}),
    ]

    diff = compute_record_diff(
        previous_records=prior,
        current_validated=current,
        schema=schema,
        source_id="src_types",
        run_id="run_02",
        now=t1,
        baseline_established=True,
    )

    assert diff.changed_keys == ["R-2", "R-3", "R-4", "R-5"]
    events_by_key = {e.record_key: e for e in diff.change_events}
    assert "R-1" not in events_by_key
    assert "R-6" not in events_by_key
    assert events_by_key["R-2"].changed_fields == ["flag_or_num"]
    assert events_by_key["R-3"].changed_fields == ["flag_or_num"]
    assert events_by_key["R-4"].changed_fields == ["note"]
    assert events_by_key["R-5"].changed_fields == ["note"]


def test_now_validation_offset_normalization_duplicate_keys_and_isolation() -> None:
    schema = _make_announcements_schema()
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    plus_three = datetime(2026, 12, 9, 14, 0, 0, tzinfo=timezone(timedelta(hours=3)))
    expected_utc = datetime(2026, 12, 9, 11, 0, 0, tzinfo=UTC)

    # Naive datetime is rejected cleanly.
    with pytest.raises(ValueError, match="timezone-aware"):
        compute_record_diff(
            previous_records=[],
            current_validated=[_announcement("SCH-2026-01")],
            schema=schema,
            source_id="src_demo",
            run_id="run_01",
            now=datetime(2026, 12, 9, 10, 0, 0),
            baseline_established=False,
        )

    # Blank source_id / run_id / record_key are rejected cleanly.
    with pytest.raises(ValueError, match="source_id"):
        compute_record_diff(
            previous_records=[],
            current_validated=[],
            schema=schema,
            source_id="   ",
            run_id="run_01",
            now=t0,
            baseline_established=False,
        )
    with pytest.raises(ValueError, match="run_id"):
        compute_record_diff(
            previous_records=[],
            current_validated=[],
            schema=schema,
            source_id="src_demo",
            run_id="",
            now=t0,
            baseline_established=False,
        )
    with pytest.raises(ValueError, match="record_key"):
        compute_record_diff(
            previous_records=[],
            current_validated=[("  ", {"id": "x"})],
            schema=schema,
            source_id="src_demo",
            run_id="run_01",
            now=t0,
            baseline_established=False,
        )

    # Duplicate keys in current_validated and previous_records raise ValueError.
    with pytest.raises(ValueError, match="Duplicate"):
        compute_record_diff(
            previous_records=[],
            current_validated=[_announcement("SCH-2026-01"), _announcement("SCH-2026-01")],
            schema=schema,
            source_id="src_demo",
            run_id="run_01",
            now=t0,
            baseline_established=False,
        )

    rec_a = Record(
        record_key="SCH-2026-01",
        data=_announcement("SCH-2026-01")[1],
        status="active",
        first_seen=t0,
        last_seen=t0,
    )
    with pytest.raises(ValueError, match="Duplicate"):
        compute_record_diff(
            previous_records=[rec_a, rec_a],
            current_validated=[_announcement("SCH-2026-01")],
            schema=schema,
            source_id="src_demo",
            run_id="run_02",
            now=expected_utc,
            baseline_established=True,
        )

    # Clock earlier than prior first_seen clamps last_seen monotonically instead of raising.
    backwards_active = compute_record_diff(
        previous_records=[rec_a],
        current_validated=[_announcement("SCH-2026-01", stipend=1900)],
        schema=schema,
        source_id="src_demo",
        run_id="run_02_backwards",
        now=t0 - timedelta(seconds=1),
        baseline_established=True,
    )
    assert backwards_active.changed_keys == ["SCH-2026-01"]
    assert backwards_active.next_records[0].first_seen == t0
    assert backwards_active.next_records[0].last_seen == t0
    assert backwards_active.next_records[0].data["stipend"] == 1900

    # Clock between first_seen and last_seen also clamps last_seen to prior last_seen.
    rec_later = Record(
        record_key="SCH-2026-01",
        data=_announcement("SCH-2026-01")[1],
        status="active",
        first_seen=t0,
        last_seen=t0 + timedelta(minutes=10),
    )
    mid_backwards = compute_record_diff(
        previous_records=[rec_later],
        current_validated=[_announcement("SCH-2026-01")],
        schema=schema,
        source_id="src_demo",
        run_id="run_02_mid_backwards",
        now=t0 + timedelta(minutes=5),
        baseline_established=True,
    )
    assert mid_backwards.next_records[0].first_seen == t0
    assert mid_backwards.next_records[0].last_seen == t0 + timedelta(minutes=10)

    # Offset-aware datetime normalizes to UTC and output payloads are isolated from caller dicts.
    input_key, input_data = _announcement("SCH-2026-01", stipend=2200)
    outcome = compute_record_diff(
        previous_records=[rec_a],
        current_validated=[(input_key, input_data)],
        schema=schema,
        source_id="src_demo",
        run_id="run_02",
        now=plus_three,
        baseline_established=True,
    )

    assert outcome.next_records[0].last_seen == expected_utc
    assert outcome.next_records[0].last_seen.tzinfo is UTC
    assert outcome.change_events[0].created_at == expected_utc
    assert outcome.change_events[0].created_at.tzinfo is UTC

    # Mutating caller input or next_records.data does not leak into change_events.
    input_data["stipend"] = 999999
    outcome.next_records[0].data["stipend"] = 888888
    assert outcome.change_events[0].after is not None
    assert outcome.change_events[0].after["stipend"] == 2200
    assert outcome.change_events[0].before is not None
    assert outcome.change_events[0].before["stipend"] == 1500

    # Non-bool flags and non-dict payload raise TypeError cleanly.
    with pytest.raises(TypeError, match="baseline_established"):
        compute_record_diff(
            previous_records=[],
            current_validated=[],
            schema=schema,
            source_id="src_demo",
            run_id="run_02",
            now=t0,
            baseline_established=1,  # type: ignore[arg-type]
        )
    with pytest.raises(TypeError, match="alert_on_gone"):
        compute_record_diff(
            previous_records=[],
            current_validated=[],
            schema=schema,
            source_id="src_demo",
            run_id="run_02",
            now=t0,
            baseline_established=True,
            alert_on_gone=1,  # type: ignore[arg-type]
        )
    with pytest.raises(TypeError, match="dict"):
        compute_record_diff(
            previous_records=[],
            current_validated=[("SCH-2026-01", "not-a-dict")],  # type: ignore[list-item]
            schema=schema,
            source_id="src_demo",
            run_id="run_02",
            now=t0,
            baseline_established=False,
        )


def test_all_prior_gone_reappearance_and_all_untracked_schema() -> None:
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=2)

    all_untracked_schema = RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=False),
            FieldDef(name="views", type="int", required=False, track_changes=False),
        ]
    )

    # All prior records are gone -> prior_active_count == 0, no div0.
    prior_gone = [
        Record(
            record_key="A-1",
            data={"id": "A-1", "views": 10},
            status="gone",
            first_seen=t0,
            last_seen=t0,
        ),
        Record(
            record_key="A-2",
            data={"id": "A-2", "views": 20},
            status="gone",
            first_seen=t0,
            last_seen=t0,
        ),
    ]

    # Reappearing gone record with now < prior first_seen clamps last_seen cleanly (no ValueError).
    backwards_reappear = compute_record_diff(
        previous_records=prior_gone,
        current_validated=[("A-1", {"id": "A-1", "views": 15})],
        schema=all_untracked_schema,
        source_id="src_untracked",
        run_id="run_bad_clock",
        now=t0 - timedelta(seconds=1),
        baseline_established=True,
    )
    backwards_by_key = {r.record_key: r for r in backwards_reappear.next_records}
    assert backwards_reappear.new_keys == ["A-1"]
    assert backwards_by_key["A-1"].status == "active"
    assert backwards_by_key["A-1"].first_seen == t0
    assert backwards_by_key["A-1"].last_seen == t0
    assert backwards_by_key["A-1"].data["views"] == 15

    # A-1 reappears, A-3 is brand new, A-2 stays gone.
    res = compute_record_diff(
        previous_records=prior_gone,
        current_validated=[("A-3", {"id": "A-3", "views": 1}), ("A-1", {"id": "A-1", "views": 99})],
        schema=all_untracked_schema,
        source_id="src_untracked",
        run_id="run_02",
        now=t1,
        baseline_established=True,
        alert_on_gone=True,
    )
    assert res.prior_active_count == 0
    assert res.churn_ratio == 0.0
    assert res.key_overlap is None
    assert res.new_keys == ["A-1", "A-3"]
    assert res.changed_keys == []
    assert res.gone_keys == []
    assert [e.record_key for e in res.change_events] == ["A-1", "A-3"]
    assert all(e.kind == "new" for e in res.change_events)

    by_key = {r.record_key: r for r in res.next_records}
    assert by_key["A-1"].status == "active"
    assert by_key["A-1"].first_seen == t0
    assert by_key["A-1"].last_seen == t1
    assert by_key["A-2"].status == "gone"
    assert by_key["A-2"].first_seen == t0
    assert by_key["A-2"].last_seen == t0
    assert by_key["A-3"].status == "active"
    assert by_key["A-3"].first_seen == t1

    # Next run mutates untracked views on active records -> 0 changed events.
    t2 = t1 + timedelta(hours=1)
    silent_update = compute_record_diff(
        previous_records=res.next_records,
        current_validated=[
            ("A-1", {"id": "A-1", "views": 500}),
            ("A-3", {"id": "A-3", "views": 600}),
        ],
        schema=all_untracked_schema,
        source_id="src_untracked",
        run_id="run_03",
        now=t2,
        baseline_established=True,
    )
    assert silent_update.changed_keys == []
    assert silent_update.change_events == []
    silent_by_key = {r.record_key: r for r in silent_update.next_records}
    assert silent_by_key["A-1"].data["views"] == 500
    assert silent_by_key["A-3"].data["views"] == 600


def test_v1_v2_v1_fixture_roundtrip_preserves_semantics_and_ulid_ordering() -> None:
    schema = _make_announcements_schema()
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)
    t2 = t0 + timedelta(hours=2)

    v1 = [
        _announcement("SCH-2026-01", views_text="142 views"),
        _announcement("SCH-2026-02", stipend=1500),
        _announcement("SCH-2026-03", stipend=1600),
        _announcement("SCH-2026-04", deadline="2026-11-15"),
        _announcement("SCH-2026-05", stipend=1700),
        _announcement("SCH-2026-06", stipend=1800),
    ]
    v2 = [
        _announcement("SCH-2026-01", views_text="209 views"),
        _announcement("SCH-2026-02", stipend=1850),
        _announcement("SCH-2026-03", stipend=1600),
        _announcement("SCH-2026-04", deadline="2026-12-01"),
        _announcement("SCH-2026-05", stipend=1700),
        _announcement("SCH-2026-07", stipend=2500),
    ]

    run1 = compute_record_diff(
        previous_records=[],
        current_validated=v1,
        schema=schema,
        source_id="src_scholarships_demo",
        run_id="run_01",
        now=t0,
        baseline_established=False,
    )
    assert run1.is_baseline is True
    assert len(run1.next_records) == 6
    assert run1.change_events == []

    run2 = compute_record_diff(
        previous_records=run1.next_records,
        current_validated=v2,
        schema=schema,
        source_id="src_scholarships_demo",
        run_id="run_02",
        now=t1,
        baseline_established=True,
    )
    assert run2.new_keys == ["SCH-2026-07"]
    assert run2.changed_keys == ["SCH-2026-02", "SCH-2026-04"]
    assert run2.gone_keys == ["SCH-2026-06"]
    assert run2.churn_ratio == pytest.approx(1 / 6)
    assert run2.key_overlap == pytest.approx(5 / 6)
    assert [(e.record_key, e.kind, e.changed_fields) for e in run2.change_events] == [
        ("SCH-2026-02", "changed", ["stipend"]),
        ("SCH-2026-04", "changed", ["deadline"]),
        ("SCH-2026-07", "new", []),
    ]

    run3 = compute_record_diff(
        previous_records=run2.next_records,
        current_validated=v1,
        schema=schema,
        source_id="src_scholarships_demo",
        run_id="run_03",
        now=t2,
        baseline_established=True,
    )
    assert run3.new_keys == ["SCH-2026-06"]
    assert run3.changed_keys == ["SCH-2026-02", "SCH-2026-04"]
    assert run3.gone_keys == ["SCH-2026-07"]
    assert [(e.record_key, e.kind, e.changed_fields) for e in run3.change_events] == [
        ("SCH-2026-02", "changed", ["stipend"]),
        ("SCH-2026-04", "changed", ["deadline"]),
        ("SCH-2026-06", "new", []),
    ]
    run3_by_key = {r.record_key: r for r in run3.next_records}
    assert run3_by_key["SCH-2026-06"].status == "active"
    assert run3_by_key["SCH-2026-06"].first_seen == t0
    assert run3_by_key["SCH-2026-06"].last_seen == t2
    assert run3_by_key["SCH-2026-07"].status == "gone"
    assert run3_by_key["SCH-2026-07"].first_seen == t1
    assert run3_by_key["SCH-2026-07"].last_seen == t1

    # Event ULIDs across runs at t1 < t2 remain strictly chronologically ordered.
    assert run2.change_events[-1].event_id < run3.change_events[0].event_id


def test_diff_module_is_pure_with_zero_io_or_forbidden_imports() -> None:
    tree = ast.parse(DIFF_MODULE_PATH.read_text(encoding="utf-8"))
    forbidden_roots = {
        "sqlite3",
        "openai",
        "anthropic",
        "httpx",
        "os",
        "io",
        "pathlib",
        "subprocess",
        "socket",
    }
    imported_modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_modules.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported_modules.add(node.module)

    for module in imported_modules:
        root = module.split(".", maxsplit=1)[0]
        assert root not in forbidden_roots, f"Forbidden I/O or SDK import in diff.py: {module}"
        assert not module.startswith("faren.api"), f"Layering violation in diff.py: {module}"
        assert not module.startswith("faren.storage"), f"DB import forbidden in diff.py: {module}"
