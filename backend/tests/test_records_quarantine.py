"""Unit tests for deterministic anomaly guard and quarantine (faren.records.quarantine)."""

from __future__ import annotations

import ast
import math
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from faren.ids import is_valid_ulid
from faren.records import (
    KEY_DRIFT_MATCH_THRESHOLD,
    MIN_PRIOR_RECORDS_FOR_CHURN_GUARD,
    AnomalyDecision,
    AnomalyKind,
    DiffOutcome,
    Expectations,
    FieldDef,
    Record,
    RecordSchema,
    compute_record_diff,
    evaluate_run_anomaly,
    select_fingerprint_fields,
)
from faren.records.quarantine import (
    KEY_DRIFT_MATCH_THRESHOLD as DIRECT_KEY_DRIFT_MATCH_THRESHOLD,
)
from faren.records.quarantine import (
    MIN_PRIOR_RECORDS_FOR_CHURN_GUARD as DIRECT_MIN_PRIOR_RECORDS_FOR_CHURN_GUARD,
)
from faren.records.quarantine import AnomalyDecision as DirectAnomalyDecision
from faren.records.quarantine import AnomalyKind as DirectAnomalyKind
from faren.records.quarantine import evaluate_run_anomaly as direct_evaluate_run_anomaly
from faren.records.quarantine import select_fingerprint_fields as direct_select_fingerprint_fields

QUARANTINE_MODULE_PATH = Path(__file__).resolve().parents[1] / "faren" / "records" / "quarantine.py"


def _make_announcements_schema() -> RecordSchema:
    """Return the 6-field schema matching the breakable announcements fixture."""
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
    url: str | None = None,
    views_text: str | None = "100 views",
) -> tuple[str, dict[str, Any]]:
    data: dict[str, Any] = {
        "id": rec_id,
        "title": title if title is not None else f"Scholarship {rec_id}",
        "deadline": deadline,
        "stipend": stipend,
        "url": url if url is not None else f"http://127.0.0.1:8765/announcements/{rec_id}",
    }
    if views_text is not None:
        data["views_text"] = views_text
    return rec_id, data


def _make_active_records(
    items: list[tuple[str, dict[str, Any]]],
    *,
    seen_at: datetime,
) -> list[Record]:
    return [
        Record(
            record_key=key,
            data=dict(data),
            status="active",
            first_seen=seen_at,
            last_seen=seen_at,
        )
        for key, data in items
    ]


def test_records_package_reexports_quarantine_symbols_and_constants() -> None:
    assert KEY_DRIFT_MATCH_THRESHOLD == 0.5
    assert MIN_PRIOR_RECORDS_FOR_CHURN_GUARD == 5
    assert KEY_DRIFT_MATCH_THRESHOLD is DIRECT_KEY_DRIFT_MATCH_THRESHOLD
    assert MIN_PRIOR_RECORDS_FOR_CHURN_GUARD is DIRECT_MIN_PRIOR_RECORDS_FOR_CHURN_GUARD
    assert AnomalyDecision is DirectAnomalyDecision
    assert AnomalyKind == DirectAnomalyKind
    assert select_fingerprint_fields is direct_select_fingerprint_fields
    assert evaluate_run_anomaly is direct_evaluate_run_anomaly


def test_initial_zero_record_run_respects_can_be_empty() -> None:
    schema = _make_announcements_schema()
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)

    empty_diff = compute_record_diff(
        previous_records=[],
        current_validated=[],
        schema=schema,
        source_id="src_demo",
        run_id="run_01",
        now=t0,
        baseline_established=False,
    )

    # baseline_established=False, 0 records, can_be_empty=False -> low_record_suspect
    disallowed = evaluate_run_anomaly(
        previous_records=[],
        current_validated=[],
        diff=empty_diff,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, can_be_empty=False),
        baseline_established=False,
        rolling_median_count=None,
        source_id="src_demo",
        run_id="run_01",
        now=t0,
    )
    assert disallowed.kind == "low_record_suspect"
    assert disallowed.apply_diff is False
    assert disallowed.events == []
    assert disallowed.non_key_match_ratio is None
    assert disallowed.reason

    # Even if min_records=0, can_be_empty=False still blocks zero records.
    disallowed_min_zero = evaluate_run_anomaly(
        previous_records=[],
        current_validated=[],
        diff=empty_diff,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=0, can_be_empty=False),
        baseline_established=False,
        rolling_median_count=None,
        source_id="src_demo",
        run_id="run_01",
        now=t0,
    )
    assert disallowed_min_zero.kind == "low_record_suspect"
    assert disallowed_min_zero.apply_diff is False
    assert disallowed_min_zero.events == []

    # baseline_established=False, 0 records, can_be_empty=True -> clean (even default min_records=1)
    allowed_default_min = evaluate_run_anomaly(
        previous_records=[],
        current_validated=[],
        diff=empty_diff,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(can_be_empty=True),
        baseline_established=False,
        rolling_median_count=None,
        source_id="src_demo",
        run_id="run_01",
        now=t0,
    )
    assert allowed_default_min.kind == "clean"
    assert allowed_default_min.apply_diff is True
    assert allowed_default_min.events == []
    assert allowed_default_min.non_key_match_ratio is None
    assert allowed_default_min.reason == "baseline_ok"

    # baseline_established=False, 0 records, can_be_empty=True, min_records=0 -> clean
    allowed_explicit = evaluate_run_anomaly(
        previous_records=[],
        current_validated=[],
        diff=empty_diff,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=0, can_be_empty=True),
        baseline_established=False,
        rolling_median_count=None,
        source_id="src_demo",
        run_id="run_01",
        now=t0,
    )
    assert allowed_explicit.kind == "clean"
    assert allowed_explicit.apply_diff is True
    assert allowed_explicit.events == []
    assert allowed_explicit.non_key_match_ratio is None

    # AnomalyDecision is frozen.
    with pytest.raises(FrozenInstanceError):
        allowed_explicit.apply_diff = False  # type: ignore[misc]


def test_low_or_zero_record_anomaly_skips_diff() -> None:
    schema = _make_announcements_schema()
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)

    v1_items = [_announcement(f"SCH-2026-0{i}", stipend=1500 + i * 100) for i in range(1, 7)]
    prior = _make_active_records(v1_items, seen_at=t0)

    # Case 1: baseline_established=True, 0 records (v3_empty) -> low_record_suspect, skips diff
    empty_diff = compute_record_diff(
        previous_records=prior,
        current_validated=[],
        schema=schema,
        source_id="src_demo",
        run_id="run_empty",
        now=t1,
        baseline_established=True,
        alert_on_gone=True,
    )
    assert len(empty_diff.change_events) == 6  # diff itself produced gone events
    decision_empty = evaluate_run_anomaly(
        previous_records=prior,
        current_validated=[],
        diff=empty_diff,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, can_be_empty=False, max_drop_ratio=0.7),
        baseline_established=True,
        rolling_median_count=6.0,
        source_id="src_demo",
        run_id="run_empty",
        now=t1,
    )
    assert decision_empty.kind == "low_record_suspect"
    assert decision_empty.apply_diff is False
    assert decision_empty.events == []
    assert decision_empty.non_key_match_ratio is None

    # Case 2: below expectations.min_records (2 records when min_records=4) -> low_record_suspect
    two_items = v1_items[:2]
    below_min_diff = compute_record_diff(
        previous_records=prior,
        current_validated=two_items,
        schema=schema,
        source_id="src_demo",
        run_id="run_below_min",
        now=t1,
        baseline_established=True,
    )
    decision_below_min = evaluate_run_anomaly(
        previous_records=prior,
        current_validated=two_items,
        diff=below_min_diff,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=4, can_be_empty=False, max_drop_ratio=0.9),
        baseline_established=True,
        rolling_median_count=6.0,
        source_id="src_demo",
        run_id="run_below_min",
        now=t1,
    )
    assert decision_below_min.kind == "low_record_suspect"
    assert decision_below_min.apply_diff is False
    assert decision_below_min.events == []
    assert decision_below_min.non_key_match_ratio is None

    # Case 3: count >= min_records, but drop > max_drop_ratio vs rolling_median_count -> suspect
    # rolling_median=10.0, count=2 -> drop_ratio = 0.8 > 0.7
    decision_drop = evaluate_run_anomaly(
        previous_records=prior,
        current_validated=two_items,
        diff=below_min_diff,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, can_be_empty=False, max_drop_ratio=0.7),
        baseline_established=True,
        rolling_median_count=10.0,
        source_id="src_demo",
        run_id="run_drop",
        now=t1,
    )
    assert decision_drop.kind == "low_record_suspect"
    assert decision_drop.apply_diff is False
    assert decision_drop.events == []
    assert decision_drop.non_key_match_ratio is None

    # Case 4: Exact drop boundary (count=3 vs median=10.0, drop_ratio == 0.7 == max_drop) -> clean
    three_items = v1_items[:3]
    boundary_diff = compute_record_diff(
        previous_records=prior,
        current_validated=three_items,
        schema=schema,
        source_id="src_demo",
        run_id="run_boundary",
        now=t1,
        baseline_established=True,
    )
    decision_boundary = evaluate_run_anomaly(
        previous_records=prior,
        current_validated=three_items,
        diff=boundary_diff,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, can_be_empty=False, max_drop_ratio=0.7),
        baseline_established=True,
        rolling_median_count=10.0,
        source_id="src_demo",
        run_id="run_boundary",
        now=t1,
    )
    assert decision_boundary.kind == "clean"
    assert decision_boundary.apply_diff is True
    assert decision_boundary.non_key_match_ratio is None


def test_mass_churn_key_drift_holds_diff_and_emits_incident_event() -> None:
    schema = _make_announcements_schema()
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)

    v1_items = [
        _announcement(
            f"SCH-2026-0{i}",
            title=f"Fellowship Track {i}",
            deadline=f"2026-11-{10 + i:02d}",
            stipend=1500 + i * 100,
            views_text=f"{50 + i} views",
        )
        for i in range(1, 7)
    ]
    prior = _make_active_records(v1_items, seen_at=t0)

    # Rewritten keys & URLs + mutated untracked views_text, identical title/deadline/stipend
    keydrift_items = [
        _announcement(
            f"LEGACY-0{i}",
            title=f"Fellowship Track {i}",
            deadline=f"2026-11-{10 + i:02d}",
            stipend=1500 + i * 100,
            url=f"http://127.0.0.1:8765/legacy/{i}",
            views_text=f"{900 + i} views",
        )
        for i in range(1, 7)
    ]
    diff = compute_record_diff(
        previous_records=prior,
        current_validated=keydrift_items,
        schema=schema,
        source_id="src_scholarships",
        run_id="run_keydrift",
        now=t1,
        baseline_established=True,
    )
    assert diff.prior_active_count == 6
    assert diff.churn_ratio == pytest.approx(1.0)
    assert len(diff.change_events) == 6

    decision = evaluate_run_anomaly(
        previous_records=prior,
        current_validated=keydrift_items,
        diff=diff,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, can_be_empty=False, max_churn_ratio=0.7),
        baseline_established=True,
        rolling_median_count=6.0,
        source_id="src_scholarships",
        run_id="run_keydrift",
        now=t1,
    )

    assert decision.kind == "key_drift"
    assert decision.apply_diff is False
    assert decision.non_key_match_ratio == pytest.approx(1.0)
    assert len(decision.events) == 1

    ev = decision.events[0]
    assert is_valid_ulid(ev.event_id)
    assert ev.source_id == "src_scholarships"
    assert ev.run_id == "run_keydrift"
    assert ev.record_key is None
    assert ev.kind == "incident"
    assert ev.changed_fields == []
    assert ev.before is None
    assert ev.quarantined is True
    assert ev.created_at == t1
    assert ev.after == {
        "reason": "key_drift",
        "churn_ratio": 1.0,
        "non_key_match_ratio": 1.0,
        "new_count": 6,
        "gone_count": 6,
    }


def test_mass_churn_bulk_rotation_applies_diff_with_single_bulk_summary_event() -> None:
    schema = _make_announcements_schema()
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)

    v1_items = [
        _announcement(
            f"SCH-2026-0{i}",
            title=f"Spring Scholarship {i}",
            deadline=f"2026-10-{10 + i:02d}",
            stipend=1400 + i * 100,
        )
        for i in range(1, 7)
    ]
    prior = _make_active_records(v1_items, seen_at=t0)

    autumn_items = [
        _announcement(
            f"AUTUMN-0{i}",
            title=f"Autumn Fellowship {i}",
            deadline=f"2027-01-{10 + i:02d}",
            stipend=2100 + i * 100,
        )
        for i in range(1, 7)
    ]
    diff = compute_record_diff(
        previous_records=prior,
        current_validated=autumn_items,
        schema=schema,
        source_id="src_scholarships",
        run_id="run_bulk",
        now=t1,
        baseline_established=True,
    )
    assert diff.prior_active_count == 6
    assert diff.churn_ratio == pytest.approx(1.0)

    decision = evaluate_run_anomaly(
        previous_records=prior,
        current_validated=autumn_items,
        diff=diff,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, can_be_empty=False, max_churn_ratio=0.7),
        baseline_established=True,
        rolling_median_count=6.0,
        source_id="src_scholarships",
        run_id="run_bulk",
        now=t1,
    )

    assert decision.kind == "bulk_rotation"
    assert decision.apply_diff is True
    assert decision.non_key_match_ratio == pytest.approx(0.0)
    assert len(decision.events) == 1

    ev = decision.events[0]
    assert is_valid_ulid(ev.event_id)
    assert ev.source_id == "src_scholarships"
    assert ev.run_id == "run_bulk"
    assert ev.record_key is None
    assert ev.kind == "bulk_summary"
    assert ev.changed_fields == []
    assert ev.before is None
    assert ev.quarantined is False
    assert ev.created_at == t1
    assert ev.after == {
        "reason": "bulk_rotation",
        "churn_ratio": 1.0,
        "non_key_match_ratio": 0.0,
        "new_count": 6,
        "gone_count": 6,
        "changed_count": 0,
    }


def test_fingerprint_field_selection_fallback_and_no_non_key_non_url_fields() -> None:
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)

    # 1. Primary: non-key, track_changes=True, type != "url"
    primary_schema = _make_announcements_schema()
    assert select_fingerprint_fields(primary_schema, ["id"]) == ["title", "deadline", "stipend"]
    # Composite key excludes every key component
    assert select_fingerprint_fields(primary_schema, ["id", "deadline"]) == ["title", "stipend"]

    # 2. Fallback: non-key, type != "url" when all non-key non-url fields have track_changes=False
    fallback_schema = RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=True),
            FieldDef(name="url", type="url", required=True, track_changes=True),
            FieldDef(name="title", type="str", required=True, track_changes=False),
            FieldDef(name="stipend", type="int", required=True, track_changes=False),
        ]
    )
    assert select_fingerprint_fields(fallback_schema, ["id"]) == ["title", "stipend"]

    # Fallback fields actively catch key drift when all non-key non-url fields are untracked!
    prior_fb = _make_active_records(
        [
            (
                f"OLD-{i}",
                {
                    "id": f"OLD-{i}",
                    "url": f"https://example.test/old/{i}",
                    "title": f"Grant {i}",
                    "stipend": 1000 + i,
                },
            )
            for i in range(1, 7)
        ],
        seen_at=t0,
    )
    curr_fb = [
        (
            f"NEW-{i}",
            {
                "id": f"NEW-{i}",
                "url": f"https://example.test/new/{i}",
                "title": f"Grant {i}",
                "stipend": 1000 + i,
            },
        )
        for i in range(1, 7)
    ]
    diff_fb = compute_record_diff(
        previous_records=prior_fb,
        current_validated=curr_fb,
        schema=fallback_schema,
        source_id="src_fb",
        run_id="run_fb",
        now=t1,
        baseline_established=True,
    )
    decision_fb = evaluate_run_anomaly(
        previous_records=prior_fb,
        current_validated=curr_fb,
        diff=diff_fb,
        schema=fallback_schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, max_churn_ratio=0.7),
        baseline_established=True,
        rolling_median_count=6.0,
        source_id="src_fb",
        run_id="run_fb",
        now=t1,
    )
    assert decision_fb.kind == "key_drift"
    assert decision_fb.apply_diff is False
    assert decision_fb.non_key_match_ratio == pytest.approx(1.0)

    # 3. Empty: only key + url fields exist -> cannot prove key_drift, classifies as bulk_rotation
    url_only_schema = RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=True),
            FieldDef(name="url", type="url", required=True, track_changes=True),
            FieldDef(name="alt_url", type="url", required=False, track_changes=False),
        ]
    )
    assert select_fingerprint_fields(url_only_schema, ["id"]) == []

    prior_url_only = _make_active_records(
        [
            (
                f"OLD-{i}",
                {"id": f"OLD-{i}", "url": f"https://example.test/old/{i}"},
            )
            for i in range(1, 7)
        ],
        seen_at=t0,
    )
    curr_url_only = [
        (
            f"NEW-{i}",
            {"id": f"NEW-{i}", "url": f"https://example.test/new/{i}"},
        )
        for i in range(1, 7)
    ]
    diff_url_only = compute_record_diff(
        previous_records=prior_url_only,
        current_validated=curr_url_only,
        schema=url_only_schema,
        source_id="src_url_only",
        run_id="run_url_only",
        now=t1,
        baseline_established=True,
    )
    decision_url_only = evaluate_run_anomaly(
        previous_records=prior_url_only,
        current_validated=curr_url_only,
        diff=diff_url_only,
        schema=url_only_schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, max_churn_ratio=0.7),
        baseline_established=True,
        rolling_median_count=6.0,
        source_id="src_url_only",
        run_id="run_url_only",
        now=t1,
    )
    assert decision_url_only.kind == "bulk_rotation"
    assert decision_url_only.apply_diff is True
    assert decision_url_only.non_key_match_ratio == pytest.approx(0.0)
    assert len(decision_url_only.events) == 1
    assert decision_url_only.events[0].kind == "bulk_summary"
    assert decision_url_only.events[0].quarantined is False


def test_mass_churn_guard_does_not_trigger_below_five_prior_records() -> None:
    schema = _make_announcements_schema()
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)

    # 4 prior active records with 100% churn (even with identical titles!) -> clean, apply_diff=True
    prior_four = _make_active_records(
        [
            _announcement(f"SCH-2026-0{i}", title=f"Fellowship {i}", stipend=1500 + i)
            for i in range(1, 5)
        ],
        seen_at=t0,
    )
    curr_four = [
        _announcement(f"LEGACY-0{i}", title=f"Fellowship {i}", stipend=1500 + i)
        for i in range(1, 5)
    ]
    diff_four = compute_record_diff(
        previous_records=prior_four,
        current_validated=curr_four,
        schema=schema,
        source_id="src_small",
        run_id="run_small",
        now=t1,
        baseline_established=True,
    )
    assert diff_four.prior_active_count == 4
    assert diff_four.churn_ratio == pytest.approx(1.0)

    decision_four = evaluate_run_anomaly(
        previous_records=prior_four,
        current_validated=curr_four,
        diff=diff_four,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, max_churn_ratio=0.7),
        baseline_established=True,
        rolling_median_count=4.0,
        source_id="src_small",
        run_id="run_small",
        now=t1,
    )
    assert decision_four.kind == "clean"
    assert decision_four.apply_diff is True
    assert decision_four.non_key_match_ratio is None
    assert decision_four.events == diff_four.change_events
    assert decision_four.events is not diff_four.change_events

    # Historical already-gone records do NOT count toward the 5-prior-active threshold:
    # 4 active + 3 already-gone -> prior_active_count == 4 -> still clean.
    historical_gone = [
        Record(
            record_key=f"HIST-GONE-0{i}",
            data=_announcement(f"HIST-GONE-0{i}", title=f"Old {i}", stipend=900 + i)[1],
            status="gone",
            first_seen=t0,
            last_seen=t0,
        )
        for i in range(1, 4)
    ]
    prior_four_plus_gone = prior_four + historical_gone
    diff_four_plus_gone = compute_record_diff(
        previous_records=prior_four_plus_gone,
        current_validated=curr_four,
        schema=schema,
        source_id="src_small",
        run_id="run_small_hist",
        now=t1,
        baseline_established=True,
    )
    assert diff_four_plus_gone.prior_active_count == 4
    decision_four_plus_gone = evaluate_run_anomaly(
        previous_records=prior_four_plus_gone,
        current_validated=curr_four,
        diff=diff_four_plus_gone,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, max_churn_ratio=0.7),
        baseline_established=True,
        rolling_median_count=4.0,
        source_id="src_small",
        run_id="run_small_hist",
        now=t1,
    )
    assert decision_four_plus_gone.kind == "clean"
    assert decision_four_plus_gone.apply_diff is True

    # Boundary: exactly 5 prior active (+ historical gone) with 100% churn triggers key_drift
    # and ignores historical gone records when computing non_key_match_ratio (5/5 == 1.0).
    prior_five = (
        _make_active_records(
            [
                _announcement(f"SCH-2026-0{i}", title=f"Fellowship {i}", stipend=1500 + i)
                for i in range(1, 6)
            ],
            seen_at=t0,
        )
        + historical_gone
    )
    curr_five = [
        _announcement(f"LEGACY-0{i}", title=f"Fellowship {i}", stipend=1500 + i)
        for i in range(1, 6)
    ]
    diff_five = compute_record_diff(
        previous_records=prior_five,
        current_validated=curr_five,
        schema=schema,
        source_id="src_five",
        run_id="run_five",
        now=t1,
        baseline_established=True,
    )
    decision_five = evaluate_run_anomaly(
        previous_records=prior_five,
        current_validated=curr_five,
        diff=diff_five,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, max_churn_ratio=0.7),
        baseline_established=True,
        rolling_median_count=5.0,
        source_id="src_five",
        run_id="run_five",
        now=t1,
    )
    assert decision_five.kind == "key_drift"
    assert decision_five.apply_diff is False
    assert decision_five.non_key_match_ratio == pytest.approx(1.0)


def test_can_be_empty_post_baseline_and_drop_ratio_edge_cases() -> None:
    schema = _make_announcements_schema()
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)

    ten_items = [_announcement(f"SCH-{i:02d}") for i in range(1, 11)]
    prior_ten = _make_active_records(ten_items, seen_at=t0)

    # 1. Legitimate empty run after baseline when can_be_empty=True does NOT fail max_drop_ratio
    #    or default min_records=1.
    empty_diff = compute_record_diff(
        previous_records=prior_ten,
        current_validated=[],
        schema=schema,
        source_id="src_opt_empty",
        run_id="run_empty_ok",
        now=t1,
        baseline_established=True,
    )
    for exp in (
        Expectations(can_be_empty=True, min_records=0, max_drop_ratio=0.7),
        Expectations(can_be_empty=True, max_drop_ratio=0.7),
    ):
        decision_empty_ok = evaluate_run_anomaly(
            previous_records=prior_ten,
            current_validated=[],
            diff=empty_diff,
            schema=schema,
            record_key=["id"],
            expectations=exp,
            baseline_established=True,
            rolling_median_count=10.0,
            source_id="src_opt_empty",
            run_id="run_empty_ok",
            now=t1,
        )
        assert decision_empty_ok.kind == "clean"
        assert decision_empty_ok.apply_diff is True
        assert decision_empty_ok.non_key_match_ratio is None

    # 2. Even with can_be_empty=True, a NON-EMPTY steep drop (> max_drop_ratio) IS caught!
    two_items = ten_items[:2]
    steep_drop_diff = compute_record_diff(
        previous_records=prior_ten,
        current_validated=two_items,
        schema=schema,
        source_id="src_opt_empty",
        run_id="run_steep_drop",
        now=t1,
        baseline_established=True,
    )
    decision_steep_drop = evaluate_run_anomaly(
        previous_records=prior_ten,
        current_validated=two_items,
        diff=steep_drop_diff,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(can_be_empty=True, min_records=0, max_drop_ratio=0.7),
        baseline_established=True,
        rolling_median_count=10.0,
        source_id="src_opt_empty",
        run_id="run_steep_drop",
        now=t1,
    )
    assert decision_steep_drop.kind == "low_record_suspect"
    assert decision_steep_drop.apply_diff is False
    assert decision_steep_drop.events == []

    # 3. IEEE 754 exact boundary: median=10.0, count=7, max_drop_ratio=0.3 -> drop == 0.3 (clean)
    seven_items = ten_items[:7]
    exact_03_diff = compute_record_diff(
        previous_records=prior_ten,
        current_validated=seven_items,
        schema=schema,
        source_id="src_opt_empty",
        run_id="run_exact_03",
        now=t1,
        baseline_established=True,
    )
    decision_exact_03 = evaluate_run_anomaly(
        previous_records=prior_ten,
        current_validated=seven_items,
        diff=exact_03_diff,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, can_be_empty=False, max_drop_ratio=0.3),
        baseline_established=True,
        rolling_median_count=10.0,
        source_id="src_opt_empty",
        run_id="run_exact_03",
        now=t1,
    )
    assert decision_exact_03.kind == "clean"
    assert decision_exact_03.apply_diff is True

    # 4. Initial run with non-empty count < min_records -> low_record_suspect
    init_low_diff = compute_record_diff(
        previous_records=[],
        current_validated=two_items,
        schema=schema,
        source_id="src_init",
        run_id="run_init",
        now=t0,
        baseline_established=False,
    )
    decision_init_low = evaluate_run_anomaly(
        previous_records=[],
        current_validated=two_items,
        diff=init_low_diff,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=5, can_be_empty=False),
        baseline_established=False,
        rolling_median_count=None,
        source_id="src_init",
        run_id="run_init",
        now=t0,
    )
    assert decision_init_low.kind == "low_record_suspect"
    assert decision_init_low.apply_diff is False
    assert decision_init_low.events == []

    # 5. rolling_median_count == 0.0 or None does not divide by zero
    decision_zero_median = evaluate_run_anomaly(
        previous_records=prior_ten,
        current_validated=two_items,
        diff=steep_drop_diff,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, can_be_empty=False, max_drop_ratio=0.1),
        baseline_established=True,
        rolling_median_count=0.0,
        source_id="src_opt_empty",
        run_id="run_zero_med",
        now=t1,
    )
    assert decision_zero_median.kind == "clean"
    assert decision_zero_median.apply_diff is True


def test_low_record_anomaly_takes_precedence_over_mass_churn() -> None:
    schema = _make_announcements_schema()
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)

    prior = _make_active_records(
        [_announcement(f"OLD-{i}", title=f"Item {i}", stipend=1000 + i) for i in range(1, 11)],
        seen_at=t0,
    )
    # Only 2 items returned (80% drop > max_drop_ratio 0.7), AND both have drifted keys
    # with churn_ratio=0.2 > max_churn_ratio=0.1 -> low_record_suspect MUST win over key_drift!
    current = [_announcement(f"NEW-{i}", title=f"Item {i}", stipend=1000 + i) for i in range(1, 3)]
    diff = compute_record_diff(
        previous_records=prior,
        current_validated=current,
        schema=schema,
        source_id="src_order",
        run_id="run_order",
        now=t1,
        baseline_established=True,
    )
    assert diff.prior_active_count == 10
    assert diff.churn_ratio == pytest.approx(0.2)

    decision = evaluate_run_anomaly(
        previous_records=prior,
        current_validated=current,
        diff=diff,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, max_drop_ratio=0.7, max_churn_ratio=0.1),
        baseline_established=True,
        rolling_median_count=10.0,
        source_id="src_order",
        run_id="run_order",
        now=t1,
    )
    assert decision.kind == "low_record_suspect"
    assert decision.apply_diff is False
    assert decision.events == []
    assert decision.non_key_match_ratio is None


def test_mass_churn_threshold_boundaries_multiset_and_normalization_semantics() -> None:
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)
    schema = _make_announcements_schema()

    # 1. churn_ratio == max_churn_ratio (strict '>' required) -> clean
    prior_ten = _make_active_records(
        [_announcement(f"SCH-{i:02d}", title=f"Item {i}", stipend=1000 + i) for i in range(1, 11)],
        seen_at=t0,
    )
    curr_seven_churn = [
        _announcement(f"SCH-{i:02d}", title=f"Item {i}", stipend=1000 + i) for i in range(1, 4)
    ] + [_announcement(f"NEW-{i:02d}", title=f"Item {i}", stipend=1000 + i) for i in range(4, 11)]
    diff_exact_churn = compute_record_diff(
        previous_records=prior_ten,
        current_validated=curr_seven_churn,
        schema=schema,
        source_id="src_bound",
        run_id="run_exact_churn",
        now=t1,
        baseline_established=True,
    )
    assert diff_exact_churn.churn_ratio == pytest.approx(0.7)
    dec_exact_churn = evaluate_run_anomaly(
        previous_records=prior_ten,
        current_validated=curr_seven_churn,
        diff=diff_exact_churn,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, max_churn_ratio=0.7),
        baseline_established=True,
        rolling_median_count=10.0,
        source_id="src_bound",
        run_id="run_exact_churn",
        now=t1,
    )
    assert dec_exact_churn.kind == "clean"
    assert dec_exact_churn.apply_diff is True
    assert dec_exact_churn.non_key_match_ratio is None

    # 2. Exact match_ratio == 0.5 boundary -> key_drift (3/6 match); 2/6 (< 0.5) -> bulk_rotation
    prior_six = _make_active_records(
        [_announcement(f"OLD-{i}", title=f"Grant {i}", stipend=1000 + i) for i in range(1, 7)],
        seen_at=t0,
    )
    half_match_curr = [
        _announcement(f"NEW-{i}", title=f"Grant {i}", stipend=1000 + i) for i in range(1, 4)
    ] + [_announcement(f"NEW-{i}", title=f"Different {i}", stipend=9000 + i) for i in range(4, 7)]
    diff_half = compute_record_diff(
        previous_records=prior_six,
        current_validated=half_match_curr,
        schema=schema,
        source_id="src_half",
        run_id="run_half",
        now=t1,
        baseline_established=True,
    )
    dec_half = evaluate_run_anomaly(
        previous_records=prior_six,
        current_validated=half_match_curr,
        diff=diff_half,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, max_churn_ratio=0.7),
        baseline_established=True,
        rolling_median_count=6.0,
        source_id="src_half",
        run_id="run_half",
        now=t1,
    )
    assert dec_half.kind == "key_drift"
    assert dec_half.apply_diff is False
    assert dec_half.non_key_match_ratio == pytest.approx(0.5)

    below_half_curr = [
        _announcement(f"NEW-{i}", title=f"Grant {i}", stipend=1000 + i) for i in range(1, 3)
    ] + [_announcement(f"NEW-{i}", title=f"Different {i}", stipend=9000 + i) for i in range(3, 7)]
    diff_below_half = compute_record_diff(
        previous_records=prior_six,
        current_validated=below_half_curr,
        schema=schema,
        source_id="src_half",
        run_id="run_below_half",
        now=t1,
        baseline_established=True,
    )
    dec_below_half = evaluate_run_anomaly(
        previous_records=prior_six,
        current_validated=below_half_curr,
        diff=diff_below_half,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, max_churn_ratio=0.7),
        baseline_established=True,
        rolling_median_count=6.0,
        source_id="src_half",
        run_id="run_below_half",
        now=t1,
    )
    assert dec_below_half.kind == "bulk_rotation"
    assert dec_below_half.apply_diff is True
    assert dec_below_half.non_key_match_ratio == pytest.approx(2 / 6)

    # 3. Partial bulk rotation where retained records also changed -> changed_count reflected
    prior_ten_rot = _make_active_records(
        [
            _announcement(f"SCH-{i:02d}", title=f"Spring Item {i}", stipend=1000 + i * 100)
            for i in range(1, 11)
        ],
        seen_at=t0,
    )
    curr_partial_rot = [
        # Retained unchanged
        _announcement("SCH-01", title="Spring Item 1", stipend=1100),
        # Retained with tracked field change
        _announcement("SCH-02", title="Spring Item 2", stipend=9999),
    ] + [
        # 8 completely different new records (8 gone + 8 new -> churn_ratio = 0.8 > 0.7)
        _announcement(f"FALL-{i:02d}", title=f"Autumn Item {i}", stipend=3000 + i * 100)
        for i in range(1, 9)
    ]
    diff_partial_rot = compute_record_diff(
        previous_records=prior_ten_rot,
        current_validated=curr_partial_rot,
        schema=schema,
        source_id="src_rot",
        run_id="run_rot",
        now=t1,
        baseline_established=True,
    )
    assert diff_partial_rot.churn_ratio == pytest.approx(0.8)
    assert diff_partial_rot.changed_keys == ["SCH-02"]
    dec_partial_rot = evaluate_run_anomaly(
        previous_records=prior_ten_rot,
        current_validated=curr_partial_rot,
        diff=diff_partial_rot,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, max_churn_ratio=0.7),
        baseline_established=True,
        rolling_median_count=10.0,
        source_id="src_rot",
        run_id="run_rot",
        now=t1,
    )
    assert dec_partial_rot.kind == "bulk_rotation"
    assert dec_partial_rot.apply_diff is True
    assert dec_partial_rot.non_key_match_ratio == pytest.approx(0.0)
    assert len(dec_partial_rot.events) == 1
    assert dec_partial_rot.events[0].kind == "bulk_summary"
    assert dec_partial_rot.events[0].quarantined is False
    assert dec_partial_rot.events[0].after == {
        "reason": "bulk_rotation",
        "churn_ratio": 0.8,
        "non_key_match_ratio": 0.0,
        "new_count": 8,
        "gone_count": 8,
        "changed_count": 1,
    }

    # 4. Multiset intersection (NOT set membership!):
    #    6 identical prior fingerprints vs 2 matching + 4 distinct -> 2/6 (< 0.5), NOT 6/6!
    prior_dups = _make_active_records(
        [
            _announcement(
                f"OLD-{i}", title="Shared Fellowship", deadline="2026-11-15", stipend=1500
            )
            for i in range(1, 7)
        ],
        seen_at=t0,
    )
    curr_dups = [
        _announcement(f"NEW-{i}", title="Shared Fellowship", deadline="2026-11-15", stipend=1500)
        for i in range(1, 3)
    ] + [
        _announcement(f"NEW-{i}", title=f"Distinct {i}", deadline="2027-02-01", stipend=2000 + i)
        for i in range(3, 7)
    ]
    diff_dups = compute_record_diff(
        previous_records=prior_dups,
        current_validated=curr_dups,
        schema=schema,
        source_id="src_dups",
        run_id="run_dups",
        now=t1,
        baseline_established=True,
    )
    dec_dups = evaluate_run_anomaly(
        previous_records=prior_dups,
        current_validated=curr_dups,
        diff=diff_dups,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, max_churn_ratio=0.7),
        baseline_established=True,
        rolling_median_count=6.0,
        source_id="src_dups",
        run_id="run_dups",
        now=t1,
    )
    assert dec_dups.kind == "bulk_rotation"
    assert dec_dups.non_key_match_ratio == pytest.approx(2 / 6)

    # 5. Unicode NFC + trim + whitespace collapse (case-preserving) and bool/int non-collision
    typed_schema = RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=True),
            FieldDef(name="label", type="str", required=True, track_changes=True),
            FieldDef(name="flag_or_num", type="int", required=False, track_changes=True),
            FieldDef(name="score", type="float", required=False, track_changes=True),
        ]
    )
    # NFD "Cafe\u0301  Grant\t1" vs NFC "  Caf\u00e9 Grant 1  ", plus score 10 vs 10.0 -> MATCH
    # flag_or_num=1 vs True and 0 vs False -> MUST NOT MATCH!
    prior_typed = _make_active_records(
        [
            (
                "OLD-1",
                {"id": "OLD-1", "label": "Cafe\u0301  Grant\n1", "flag_or_num": 1, "score": 10},
            ),
            (
                "OLD-2",
                {"id": "OLD-2", "label": "Cafe\u0301  Grant 2", "flag_or_num": 0, "score": 20},
            ),
            ("OLD-3", {"id": "OLD-3", "label": "CaseSensitive", "flag_or_num": 3, "score": 30}),
            (
                "OLD-4",
                {"id": "OLD-4", "label": "  Match\tFour  ", "flag_or_num": None, "score": 40},
            ),
            ("OLD-5", {"id": "OLD-5", "label": "BoolTrap One", "flag_or_num": 1, "score": 50}),
            ("OLD-6", {"id": "OLD-6", "label": "BoolTrap Zero", "flag_or_num": 0, "score": 60}),
        ],
        seen_at=t0,
    )
    curr_typed: list[tuple[str, dict[str, Any]]] = [
        # NFC + whitespace collapse + 10.0 == 10 -> matches OLD-1
        (
            "NEW-1",
            {"id": "NEW-1", "label": "  Caf\u00e9 Grant 1 ", "flag_or_num": 1, "score": 10.0},
        ),
        # NFC + whitespace collapse -> matches OLD-2
        ("NEW-2", {"id": "NEW-2", "label": "Caf\u00e9 Grant 2", "flag_or_num": 0, "score": 20.0}),
        # Lowercase differs (case-preserving!) -> does NOT match OLD-3
        ("NEW-3", {"id": "NEW-3", "label": "casesensitive", "flag_or_num": 3, "score": 30}),
        # Missing optional field == None -> matches OLD-4
        ("NEW-4", {"id": "NEW-4", "label": "Match Four", "score": 40.0}),
        # bool True != int 1 -> does NOT match OLD-5
        ("NEW-5", {"id": "NEW-5", "label": "BoolTrap One", "flag_or_num": True, "score": 50}),
        # bool False != int 0 -> does NOT match OLD-6
        ("NEW-6", {"id": "NEW-6", "label": "BoolTrap Zero", "flag_or_num": False, "score": 60}),
    ]
    diff_typed = compute_record_diff(
        previous_records=prior_typed,
        current_validated=curr_typed,
        schema=typed_schema,
        source_id="src_typed",
        run_id="run_typed",
        now=t1,
        baseline_established=True,
    )
    dec_typed = evaluate_run_anomaly(
        previous_records=prior_typed,
        current_validated=curr_typed,
        diff=diff_typed,
        schema=typed_schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, max_churn_ratio=0.7),
        baseline_established=True,
        rolling_median_count=6.0,
        source_id="src_typed",
        run_id="run_typed",
        now=t1,
    )
    # Exactly 3 of 6 match (OLD-1, OLD-2, OLD-4); OLD-3/OLD-5/OLD-6 did NOT falsely match
    assert dec_typed.non_key_match_ratio == pytest.approx(3 / 6)
    assert dec_typed.kind == "key_drift"


def test_input_validation_and_offset_datetime_normalization() -> None:
    schema = _make_announcements_schema()
    t0 = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    plus_three = datetime(2026, 12, 9, 14, 0, 0, tzinfo=timezone(timedelta(hours=3)))
    expected_utc = datetime(2026, 12, 9, 11, 0, 0, tzinfo=UTC)

    prior = _make_active_records(
        [_announcement(f"OLD-{i}", title=f"Grant {i}", stipend=1000 + i) for i in range(1, 7)],
        seen_at=t0,
    )
    curr = [_announcement(f"NEW-{i}", title=f"Grant {i}", stipend=1000 + i) for i in range(1, 7)]
    diff = compute_record_diff(
        previous_records=prior,
        current_validated=curr,
        schema=schema,
        source_id="src_tz",
        run_id="run_tz",
        now=plus_three,
        baseline_established=True,
    )

    # Offset-aware datetime normalizes to UTC on emitted incident event
    decision = evaluate_run_anomaly(
        previous_records=prior,
        current_validated=curr,
        diff=diff,
        schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1, max_churn_ratio=0.7),
        baseline_established=True,
        rolling_median_count=6.0,
        source_id="src_tz",
        run_id="run_tz",
        now=plus_three,
    )
    assert decision.kind == "key_drift"
    assert decision.events[0].created_at == expected_utc
    assert decision.events[0].created_at.tzinfo is UTC

    # Naive datetime rejected
    with pytest.raises(ValueError, match="timezone-aware"):
        evaluate_run_anomaly(
            previous_records=prior,
            current_validated=curr,
            diff=diff,
            schema=schema,
            record_key=["id"],
            expectations=Expectations(),
            baseline_established=True,
            rolling_median_count=6.0,
            source_id="src_tz",
            run_id="run_tz",
            now=datetime(2026, 12, 9, 11, 0, 0),
        )

    # Blank source_id / run_id rejected
    with pytest.raises(ValueError, match="source_id"):
        evaluate_run_anomaly(
            previous_records=prior,
            current_validated=curr,
            diff=diff,
            schema=schema,
            record_key=["id"],
            expectations=Expectations(),
            baseline_established=True,
            rolling_median_count=6.0,
            source_id="  ",
            run_id="run_tz",
            now=expected_utc,
        )
    with pytest.raises(ValueError, match="run_id"):
        evaluate_run_anomaly(
            previous_records=prior,
            current_validated=curr,
            diff=diff,
            schema=schema,
            record_key=["id"],
            expectations=Expectations(),
            baseline_established=True,
            rolling_median_count=6.0,
            source_id="src_tz",
            run_id="",
            now=expected_utc,
        )

    # Non-bool baseline_established rejected
    with pytest.raises(TypeError, match="baseline_established"):
        evaluate_run_anomaly(
            previous_records=prior,
            current_validated=curr,
            diff=diff,
            schema=schema,
            record_key=["id"],
            expectations=Expectations(),
            baseline_established=1,  # type: ignore[arg-type]
            rolling_median_count=6.0,
            source_id="src_tz",
            run_id="run_tz",
            now=expected_utc,
        )

    # Invalid rolling_median_count values (bool, negative, NaN, Inf) rejected
    with pytest.raises(TypeError, match="rolling_median_count"):
        evaluate_run_anomaly(
            previous_records=prior,
            current_validated=curr,
            diff=diff,
            schema=schema,
            record_key=["id"],
            expectations=Expectations(),
            baseline_established=True,
            rolling_median_count=True,
            source_id="src_tz",
            run_id="run_tz",
            now=expected_utc,
        )
    for bad_median in (-1.0, math.nan, math.inf):
        with pytest.raises(ValueError, match="rolling_median_count"):
            evaluate_run_anomaly(
                previous_records=prior,
                current_validated=curr,
                diff=diff,
                schema=schema,
                record_key=["id"],
                expectations=Expectations(),
                baseline_established=True,
                rolling_median_count=bad_median,
                source_id="src_tz",
                run_id="run_tz",
                now=expected_utc,
            )

    # select_fingerprint_fields rejects bare str, empty sequence, and unknown field names
    with pytest.raises(TypeError, match="record_key"):
        select_fingerprint_fields(schema, "id")
    with pytest.raises(ValueError, match="record_key"):
        select_fingerprint_fields(schema, [])
    with pytest.raises(ValueError, match="unknown_field"):
        select_fingerprint_fields(schema, ["unknown_field"])

    # Duplicate keys in previous_records or current_validated rejected
    with pytest.raises(ValueError, match="Duplicate"):
        evaluate_run_anomaly(
            previous_records=[prior[0], prior[0]],
            current_validated=curr,
            diff=diff,
            schema=schema,
            record_key=["id"],
            expectations=Expectations(),
            baseline_established=True,
            rolling_median_count=6.0,
            source_id="src_tz",
            run_id="run_tz",
            now=expected_utc,
        )
    with pytest.raises(ValueError, match="Duplicate"):
        evaluate_run_anomaly(
            previous_records=prior,
            current_validated=[curr[0], curr[0]],
            diff=diff,
            schema=schema,
            record_key=["id"],
            expectations=Expectations(),
            baseline_established=True,
            rolling_median_count=6.0,
            source_id="src_tz",
            run_id="run_tz",
            now=expected_utc,
        )

    # Blank record_key and non-dict payload in current_validated rejected
    with pytest.raises(ValueError, match="record_key"):
        evaluate_run_anomaly(
            previous_records=prior,
            current_validated=[("  ", {"id": "x"})],
            diff=diff,
            schema=schema,
            record_key=["id"],
            expectations=Expectations(),
            baseline_established=True,
            rolling_median_count=6.0,
            source_id="src_tz",
            run_id="run_tz",
            now=expected_utc,
        )
    with pytest.raises(TypeError, match="dict"):
        evaluate_run_anomaly(
            previous_records=prior,
            current_validated=[("NEW-1", "not-a-dict")],  # type: ignore[list-item]
            diff=diff,
            schema=schema,
            record_key=["id"],
            expectations=Expectations(),
            baseline_established=True,
            rolling_median_count=6.0,
            source_id="src_tz",
            run_id="run_tz",
            now=expected_utc,
        )

    # Mismatched diff.gone_keys / diff.new_keys missing from record sequences raises ValueError
    mismatched_new_diff = DiffOutcome(
        is_baseline=False,
        next_records=[],
        change_events=[],
        new_keys=["MISSING-NEW"],
        changed_keys=[],
        gone_keys=["OLD-1"],
        prior_active_count=6,
        churn_ratio=1.0,
        key_overlap=0.0,
    )
    with pytest.raises(ValueError, match="MISSING-NEW"):
        evaluate_run_anomaly(
            previous_records=prior,
            current_validated=curr,
            diff=mismatched_new_diff,
            schema=schema,
            record_key=["id"],
            expectations=Expectations(),
            baseline_established=True,
            rolling_median_count=6.0,
            source_id="src_tz",
            run_id="run_tz",
            now=expected_utc,
        )

    mismatched_gone_diff = DiffOutcome(
        is_baseline=False,
        next_records=[],
        change_events=[],
        new_keys=["NEW-1"],
        changed_keys=[],
        gone_keys=["MISSING-GONE"],
        prior_active_count=6,
        churn_ratio=1.0,
        key_overlap=0.0,
    )
    with pytest.raises(ValueError, match="MISSING-GONE"):
        evaluate_run_anomaly(
            previous_records=prior,
            current_validated=curr,
            diff=mismatched_gone_diff,
            schema=schema,
            record_key=["id"],
            expectations=Expectations(),
            baseline_established=True,
            rolling_median_count=6.0,
            source_id="src_tz",
            run_id="run_tz",
            now=expected_utc,
        )


def test_quarantine_module_is_pure_with_zero_io_or_forbidden_imports() -> None:
    tree = ast.parse(QUARANTINE_MODULE_PATH.read_text(encoding="utf-8"))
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
        assert root not in forbidden_roots, (
            f"Forbidden I/O or SDK import in quarantine.py: {module}"
        )
        assert not module.startswith("faren.api"), f"Layering violation in quarantine.py: {module}"
        assert not module.startswith("faren.storage"), (
            f"DB import forbidden in quarantine.py: {module}"
        )
