"""TDD tests for M2c core model updates, repositories, active-first cursor v2, and C1/m2/m3/m11."""

from __future__ import annotations

import base64
import json
import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from faren.radar.models import ChangeEvent, RunResult
from faren.records.models import (
    MAX_FIELD_LABEL_LENGTH,
    FieldDef,
    Record,
    RecordSchema,
    RecordStatus,
    schemas_match_for_lock,
)
from faren.sources.models import (
    BuiltinExtractorRef,
    FetchPlan,
    SnapshotBundle,
    SnapshotDoc,
    SourceSpec,
)
from faren.storage.db import Database
from faren.storage.repositories import (
    ChangeEventRepository,
    ExploreSessionRepository,
    ExploreSessionRow,
    InvalidCursorError,
    LatestRunEventSummary,
    ProbationVerificationRepository,
    ProbationVerificationRow,
    RecordRepository,
    RunRepository,
    RunRow,
    SnapshotRepository,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
    decode_record_cursor,
    encode_record_cursor,
)

_BASE_TS = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
_SHA256_A = "a" * 64


def _b64url_json(payload: object) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _make_source(
    source_id: str,
    *,
    name: str = "Scholarships",
    seed_url: str = "https://example.org/grants",
    active_spec_version: int | None = 1,
    graduation_state: str = "exploring",
    schema_locked: bool = False,
    probation_verified_runs: int = 0,
    probation_required_runs: int = 2,
    last_run_at: datetime | None = None,
    created_at: datetime = _BASE_TS,
    updated_at: datetime | None = None,
) -> SourceRow:
    return SourceRow.model_validate(
        {
            "source_id": source_id,
            "name": name,
            "seed_url": seed_url,
            "active_spec_version": active_spec_version,
            "graduation_state": graduation_state,
            "health_state": "healthy",
            "baseline_established": False,
            "consecutive_suspect_runs": 0,
            "schema_locked": schema_locked,
            "probation_verified_runs": probation_verified_runs,
            "probation_required_runs": probation_required_runs,
            "last_healthy_bundle_id": None,
            "last_run_at": last_run_at,
            "last_healthy_at": None,
            "created_at": created_at,
            "updated_at": updated_at if updated_at is not None else created_at,
        }
    )


def _make_spec(version: int = 1, seed_url: str = "https://example.org/grants") -> SourceSpec:
    return SourceSpec(
        version=version,
        fetch_plan=FetchPlan(seed_urls=[seed_url]),
        record_schema=RecordSchema(
            fields=[
                FieldDef(name="id", type="str", required=True, label="Kimlik"),
                FieldDef(name="title", type="str", required=True, label="Başlık"),
            ]
        ),
        record_key=["id"],
        extractor=BuiltinExtractorRef(builtin_id="fixture_announcements_v1"),
    )


def _make_bundle(
    bundle_id: str,
    source_id: str,
    *,
    fetched_at: datetime = _BASE_TS,
) -> SnapshotBundle:
    return SnapshotBundle(
        bundle_id=bundle_id,
        source_id=source_id,
        fetched_at=fetched_at,
        documents=[
            SnapshotDoc(
                url="https://example.org/grants",
                content_type="text/html; charset=utf-8",
                status_code=200,
                sha256=_SHA256_A,
                raw_bytes_path="doc_000.bin",
            )
        ],
    )


def test_field_def_label_validation_and_schema_lock_ignores_label() -> None:
    """FieldDef.label enforces single-line <= 40 chars and Schema Lock ignores label (m3 / C11)."""
    assert MAX_FIELD_LABEL_LENGTH == 40

    default_field = FieldDef(name="title", type="str")
    assert default_field.label is None

    trimmed_field = FieldDef(name="title", type="str", label="  Burs Başlığı  ")
    assert trimmed_field.label == "Burs Başlığı"

    exact_40 = "a" * 40
    assert FieldDef(name="title", type="str", label=exact_40).label == exact_40

    # Exceeding 40 chars after trim is rejected.
    with pytest.raises(ValidationError):
        FieldDef(name="title", type="str", label="a" * 41)

    # Blank, multi-line, or control characters are rejected.
    for bad_label in (
        "",
        "   ",
        "Line 1\nLine 2",
        "Line 1\rLine 2",
        "Trailing\n",
        "Tab\tHere",
        "Null\x00Byte",
        "Del\x7fChar",
        "Unicode\u2028Sep",
        "Unicode\u2029Sep",
    ):
        with pytest.raises(ValidationError):
            FieldDef(name="title", type="str", label=bad_label)

    # Schema Lock equality ignores FieldDef.label and field ordering, but rejects semantic changes.
    schema_a = RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=True, label="ID"),
            FieldDef(
                name="title",
                type="str",
                required=True,
                track_changes=True,
                label="Burs Başlığı",
            ),
            FieldDef(
                name="views",
                type="int",
                required=False,
                track_changes=False,
                label=None,
            ),
        ]
    )
    schema_same_diff_labels = RecordSchema(
        fields=[
            FieldDef(
                name="views",
                type="int",
                required=False,
                track_changes=False,
                label="Görüntülenme",
            ),
            FieldDef(name="id", type="str", required=True, track_changes=True),
            FieldDef(
                name="title",
                type="str",
                required=True,
                track_changes=True,
                label="İlan Adı",
            ),
        ]
    )
    assert schemas_match_for_lock(schema_a, schema_same_diff_labels, ["id"], ["id"]) is True

    # Record key mismatch (different field or different order) fails Schema Lock.
    assert schemas_match_for_lock(schema_a, schema_same_diff_labels, ["id"], ["title"]) is False
    assert (
        schemas_match_for_lock(schema_a, schema_same_diff_labels, ["id", "title"], ["title", "id"])
        is False
    )

    # Changing type, required, track_changes, or field set fails Schema Lock.
    schema_diff_type = RecordSchema(
        fields=[
            FieldDef(name="id", type="int", required=True, track_changes=True),
            FieldDef(name="title", type="str", required=True, track_changes=True),
            FieldDef(name="views", type="int", required=False, track_changes=False),
        ]
    )
    schema_diff_required = RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=True),
            FieldDef(name="title", type="str", required=False, track_changes=True),
            FieldDef(name="views", type="int", required=False, track_changes=False),
        ]
    )
    schema_diff_track = RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=True),
            FieldDef(name="title", type="str", required=True, track_changes=True),
            FieldDef(name="views", type="int", required=False, track_changes=True),
        ]
    )
    schema_extra_field = RecordSchema(
        fields=[
            *schema_a.fields,
            FieldDef(name="deadline", type="date", required=False, track_changes=True),
        ]
    )
    for mutated in (
        schema_diff_type,
        schema_diff_required,
        schema_diff_track,
        schema_extra_field,
    ):
        assert schemas_match_for_lock(schema_a, mutated, ["id"], ["id"]) is False


async def test_records_pagination_active_before_gone_and_v2_cursor(tmp_path: Path) -> None:
    """RecordRepository orders active before gone using cursor v3 and rejects legacy cursors."""
    # Verify cursor v3 encoding/decoding contract directly.
    c_active = encode_record_cursor("REC-02")
    assert decode_record_cursor(c_active) == ("active", 2147483647, "REC-02")
    c_gone = encode_record_cursor("REC-01\x1fİstanbul", status="gone", position=4)
    assert decode_record_cursor(c_gone) == ("gone", 4, "REC-01\x1fİstanbul")

    # Decode raw payload to verify exact v3 JSON structure.
    padded = c_gone + ("=" * ((-len(c_gone)) % 4))
    raw_payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    assert raw_payload == {"v": 3, "t": "records", "s": "gone", "p": 4, "k": "REC-01\x1fİstanbul"}

    # Legacy v1 and v2 cursors MUST be rejected with InvalidCursorError.
    legacy_v1 = _b64url_json({"v": 1, "t": "records", "k": "REC-02"})
    with pytest.raises(InvalidCursorError):
        decode_record_cursor(legacy_v1)
    legacy_v2 = _b64url_json({"v": 2, "t": "records", "s": "active", "k": "REC-02"})
    with pytest.raises(InvalidCursorError):
        decode_record_cursor(legacy_v2)

    # Invalid status inside v2 payload is also rejected.
    bad_status_v2 = _b64url_json({"v": 3, "t": "records", "s": "deleted", "p": 0, "k": "REC-02"})
    with pytest.raises(InvalidCursorError):
        decode_record_cursor(bad_status_v2)

    db = Database(tmp_path / "records_v2.db")
    await db.initialize()
    try:

        def _seed(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(conn, _make_source("src_1"))
            SourceRepository.insert(conn, _make_source("src_2"))
            mixed: list[tuple[str, RecordStatus]] = [
                ("REC-01", "gone"),
                ("REC-02", "active"),
                ("REC-03", "gone"),
                ("REC-04", "active"),
                ("REC-05", "gone"),
                ("REC-06", "active"),
                ("REC-07", "active"),
            ]
            RecordRepository.upsert_many(
                conn,
                "src_1",
                [
                    Record(
                        record_key=k,
                        data={"id": k, "title": f"Item {k}"},
                        status=st,
                        first_seen=_BASE_TS,
                        last_seen=_BASE_TS,
                    )
                    for k, st in mixed
                ],
            )
            RecordRepository.insert(
                conn,
                "src_2",
                Record(
                    record_key="OTHER-01",
                    data={"id": "OTHER-01"},
                    status="active",
                    first_seen=_BASE_TS,
                    last_seen=_BASE_TS,
                ),
            )

        await db.run(_seed)

        def _walk_and_verify(conn: sqlite3.Connection) -> None:
            # 1) status='all', limit=3 forces page boundary right across active -> gone transition.
            seen: list[tuple[str, str]] = []
            cursor: str | None = None
            pages = 0
            while True:
                page = RecordRepository.list_paginated(
                    conn, "src_1", status="all", limit=3, cursor=cursor
                )
                assert page.total_count == 7
                seen.extend((r.status, r.record_key) for r in page.items)
                pages += 1
                if page.next_cursor is None:
                    break
                cursor = page.next_cursor
            assert pages == 3
            assert seen == [
                ("active", "REC-02"),
                ("active", "REC-04"),
                ("active", "REC-06"),
                ("active", "REC-07"),
                ("gone", "REC-01"),
                ("gone", "REC-03"),
                ("gone", "REC-05"),
            ]

            # 2) status='all' with limit=2 also walks every record with zero skips/dups.
            seen_2: list[str] = []
            cursor = None
            while True:
                page = RecordRepository.list_paginated(
                    conn, "src_1", status="all", limit=2, cursor=cursor
                )
                seen_2.extend(r.record_key for r in page.items)
                if page.next_cursor is None:
                    break
                cursor = page.next_cursor
            assert seen_2 == [
                "REC-02",
                "REC-04",
                "REC-06",
                "REC-07",
                "REC-01",
                "REC-03",
                "REC-05",
            ]

            # 3) Filtered status='gone' paginates cleanly and rejects an 'active' cursor.
            g1 = RecordRepository.list_paginated(conn, "src_1", status="gone", limit=2)
            assert g1.total_count == 3
            assert [r.record_key for r in g1.items] == ["REC-01", "REC-03"]
            assert g1.next_cursor is not None
            assert decode_record_cursor(g1.next_cursor) == ("gone", 2147483647, "REC-03")
            g2 = RecordRepository.list_paginated(
                conn, "src_1", status="gone", limit=2, cursor=g1.next_cursor
            )
            assert [r.record_key for r in g2.items] == ["REC-05"]
            assert g2.next_cursor is None

            with pytest.raises(InvalidCursorError):
                RecordRepository.list_paginated(
                    conn, "src_1", status="gone", limit=2, cursor=c_active
                )

            # 4) Legacy v1 cursor rejected by list_paginated.
            with pytest.raises(InvalidCursorError):
                RecordRepository.list_paginated(
                    conn, "src_1", status="all", limit=2, cursor=legacy_v1
                )

            # 5) EXPLAIN QUERY PLAN uses idx_records_source_status for initial + keyset seek.
            for sql, params in (
                (
                    """
                    EXPLAIN QUERY PLAN
                    SELECT record_key, data_json, status, first_seen, last_seen
                    FROM records
                    WHERE source_id = ?
                    ORDER BY status ASC, record_key ASC
                    LIMIT ?
                    """,
                    ("src_1", 10),
                ),
                (
                    """
                    EXPLAIN QUERY PLAN
                    SELECT record_key, data_json, status, first_seen, last_seen
                    FROM records
                    WHERE source_id = ?
                      AND (status, record_key) > (?, ?)
                    ORDER BY status ASC, record_key ASC
                    LIMIT ?
                    """,
                    ("src_1", "active", "REC-04", 10),
                ),
            ):
                plan_rows = conn.execute(sql, params).fetchall()
                plan_text = " ".join(str(r["detail"]) for r in plan_rows)
                assert "idx_records_source_status" in plan_text
                assert "USE TEMP B-TREE" not in plan_text

            # 6) delete_all_for_source deletes only src_1's records.
            assert RecordRepository.delete_all_for_source(conn, "src_1") == 7
            assert RecordRepository.count_by_source(conn, "src_1") == 0
            assert RecordRepository.count_by_source(conn, "src_2") == 1

        await db.run(_walk_and_verify)
    finally:
        await db.close()


async def test_probation_fingerprints_are_scoped_by_spec_version(tmp_path: Path) -> None:
    """Probation fingerprints and distinct verified counts are strictly spec_version-scoped (C3)."""
    db = Database(tmp_path / "probation.db")
    await db.initialize()
    try:
        t0 = _BASE_TS
        t1 = t0 + timedelta(minutes=1)
        t2 = t0 + timedelta(minutes=2)
        t3 = t0 + timedelta(minutes=3)
        t4 = t0 + timedelta(minutes=4)
        t5 = t0 + timedelta(minutes=5)

        def _exercise(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(conn, _make_source("src_1", graduation_state="probation"))
            SourceRepository.insert(conn, _make_source("src_other", graduation_state="probation"))
            SnapshotRepository.insert(conn, _make_bundle("bnd_1", "src_1", fetched_at=t0))
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_1",
                    source_id="src_1",
                    spec_version=1,
                    status="ok",
                    started_at=t0,
                    finished_at=t1,
                    duration_ms=1000.0,
                ),
            )

            # Verified under spec v1 (inserted twice for same fp_a to test DISTINCT counting).
            ProbationVerificationRepository.insert(
                conn,
                ProbationVerificationRow(
                    verification_id="pv_1",
                    source_id="src_1",
                    spec_version=1,
                    run_id="run_1",
                    bundle_id="bnd_1",
                    record_set_fingerprint="fp_a",
                    outcome="verified",
                    overlap_score=1.0,
                    grounded_canary_count=5,
                    canary_model="openrouter/model-b:free",
                    used_distinct_model=True,
                    llm_calls=1,
                    total_tokens=900,
                    detail="Matched 5/5 grounded canary records",
                    created_at=t0,
                ),
            )
            ProbationVerificationRepository.insert(
                conn,
                ProbationVerificationRow(
                    verification_id="pv_2",
                    source_id="src_1",
                    spec_version=1,
                    run_id=None,  # Replay verification has no run_id
                    bundle_id="bnd_1",
                    record_set_fingerprint="fp_a",
                    outcome="verified",
                    overlap_score=0.8,
                    grounded_canary_count=5,
                    canary_model="openrouter/model-b:free",
                    used_distinct_model=True,
                    llm_calls=1,
                    total_tokens=850,
                    created_at=t1,
                ),
            )
            # Non-verified outcomes must NEVER satisfy has_verified_fingerprint or count_distinct.
            ProbationVerificationRepository.insert(
                conn,
                ProbationVerificationRow(
                    verification_id="pv_3",
                    source_id="src_1",
                    spec_version=1,
                    run_id="run_1",
                    bundle_id="bnd_1",
                    record_set_fingerprint="fp_inconclusive",
                    outcome="inconclusive",
                    overlap_score=None,
                    grounded_canary_count=2,
                    llm_calls=2,
                    total_tokens=1200,
                    detail="Fewer than 3 grounded canary records",
                    created_at=t2,
                ),
            )
            ProbationVerificationRepository.insert(
                conn,
                ProbationVerificationRow(
                    verification_id="pv_4",
                    source_id="src_1",
                    spec_version=1,
                    run_id=None,
                    bundle_id="bnd_1",
                    record_set_fingerprint="fp_skipped",
                    outcome="unchanged_skipped",
                    llm_calls=0,
                    total_tokens=0,
                    created_at=t3,
                ),
            )
            diff_rows: list[dict[str, Any]] = [
                {
                    "record_key": "SCH-01",
                    "field": "stipend",
                    "canary_value": 1500,
                    "extractor_value": 1200,
                    "status": "mismatch",
                }
            ]
            ProbationVerificationRepository.insert(
                conn,
                ProbationVerificationRow(
                    verification_id="pv_5",
                    source_id="src_1",
                    spec_version=1,
                    run_id="run_1",
                    bundle_id="bnd_1",
                    record_set_fingerprint="fp_failed",
                    outcome="failed",
                    overlap_score=0.2,
                    grounded_canary_count=5,
                    canary_model="openrouter/model-c:free",
                    used_distinct_model=True,
                    llm_calls=2,
                    total_tokens=1800,
                    diff_table=diff_rows,
                    detail="canary_mismatch: overlap 0.20 < 0.60",
                    created_at=t4,
                ),
            )
            # Second distinct verified fingerprint under v1 (via replay: run_id=None).
            ProbationVerificationRepository.insert(
                conn,
                ProbationVerificationRow(
                    verification_id="pv_6",
                    source_id="src_1",
                    spec_version=1,
                    run_id=None,
                    bundle_id="bnd_1",
                    record_set_fingerprint="fp_b",
                    outcome="verified",
                    overlap_score=1.0,
                    grounded_canary_count=5,
                    canary_model="openrouter/model-b:free",
                    used_distinct_model=False,
                    llm_calls=1,
                    total_tokens=800,
                    created_at=t5,
                ),
            )
            # Unrelated source with spec v2 verified fp_a must NOT leak into src_1 v2!
            ProbationVerificationRepository.insert(
                conn,
                ProbationVerificationRow(
                    verification_id="pv_other",
                    source_id="src_other",
                    spec_version=2,
                    run_id=None,
                    bundle_id=None,
                    record_set_fingerprint="fp_a",
                    outcome="verified",
                    overlap_score=1.0,
                    grounded_canary_count=4,
                    llm_calls=1,
                    total_tokens=700,
                    created_at=t5,
                ),
            )

            # C3: v1 fingerprints match v1 ONLY, NEVER v2.
            assert (
                ProbationVerificationRepository.has_verified_fingerprint(conn, "src_1", 1, "fp_a")
                is True
            )
            assert (
                ProbationVerificationRepository.has_verified_fingerprint(conn, "src_1", 1, "fp_b")
                is True
            )
            assert (
                ProbationVerificationRepository.has_verified_fingerprint(
                    conn, "src_1", 1, "fp_inconclusive"
                )
                is False
            )
            assert (
                ProbationVerificationRepository.has_verified_fingerprint(
                    conn, "src_1", 1, "fp_skipped"
                )
                is False
            )
            assert (
                ProbationVerificationRepository.has_verified_fingerprint(
                    conn, "src_1", 1, "fp_failed"
                )
                is False
            )
            assert ProbationVerificationRepository.count_distinct_verified(conn, "src_1", 1) == 2

            # Spec version 2 has zero verified fingerprints despite v1 having fp_a & fp_b.
            assert (
                ProbationVerificationRepository.has_verified_fingerprint(conn, "src_1", 2, "fp_a")
                is False
            )
            assert (
                ProbationVerificationRepository.has_verified_fingerprint(conn, "src_1", 2, "fp_b")
                is False
            )
            assert ProbationVerificationRepository.count_distinct_verified(conn, "src_1", 2) == 0

            # list_for_source returns newest-first and preserves nullable fields cleanly.
            listed = ProbationVerificationRepository.list_for_source(conn, "src_1")
            assert [row.verification_id for row in listed] == [
                "pv_6",
                "pv_5",
                "pv_4",
                "pv_3",
                "pv_2",
                "pv_1",
            ]
            assert listed[0].run_id is None
            assert listed[0].used_distinct_model is False
            assert listed[3].used_distinct_model is None

            # latest_failure_for_source returns pv_5 with structured diff_table.
            latest_fail = ProbationVerificationRepository.latest_failure_for_source(conn, "src_1")
            assert latest_fail is not None
            assert latest_fail.verification_id == "pv_5"
            assert latest_fail.diff_table == diff_rows
            assert latest_fail.detail == "canary_mismatch: overlap 0.20 < 0.60"
            assert (
                ProbationVerificationRepository.latest_failure_for_source(
                    conn, "src_1", spec_version=1
                )
                == latest_fail
            )
            assert (
                ProbationVerificationRepository.latest_failure_for_source(
                    conn, "src_1", spec_version=2
                )
                is None
            )
            assert ProbationVerificationRepository.latest_failure_for_source(conn, "src_other") is (
                None
            )

        await db.run(_exercise)
    finally:
        await db.close()


async def test_latest_run_summary_honors_c1_and_counts_beyond_50_events(tmp_path: Path) -> None:
    """latest_run_summary counts > 50 non-quarantined events at last_run_at and honors C1 (m2)."""
    db = Database(tmp_path / "summary.db")
    await db.initialize()
    try:
        t_prev = _BASE_TS
        t_run1 = _BASE_TS + timedelta(minutes=10)
        t_run2 = _BASE_TS + timedelta(minutes=20)
        t_quarantined_only = _BASE_TS + timedelta(minutes=30)

        def _seed(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(conn, _make_source("src_1", last_run_at=t_run1))
            SourceRepository.insert(conn, _make_source("src_2", last_run_at=t_run1))
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_1",
                    source_id="src_1",
                    spec_version=1,
                    status="ok",
                    started_at=t_run1 - timedelta(seconds=5),
                    finished_at=t_run1,
                    duration_ms=5000.0,
                ),
            )
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_2",
                    source_id="src_2",
                    spec_version=1,
                    status="ok",
                    started_at=t_run1 - timedelta(seconds=5),
                    finished_at=t_run1,
                    duration_ms=5000.0,
                ),
            )

            events: list[ChangeEvent] = []
            # 25 new + 20 changed + 15 gone = 60 non-quarantined events at t_run1 (> 50 page cap).
            for i in range(25):
                events.append(
                    ChangeEvent(
                        event_id=f"evt_new_{i:03d}",
                        source_id="src_1",
                        run_id="run_1",
                        record_key=f"N-{i:03d}",
                        kind="new",
                        after={"id": f"N-{i:03d}"},
                        created_at=t_run1,
                    )
                )
            for i in range(20):
                events.append(
                    ChangeEvent(
                        event_id=f"evt_chg_{i:03d}",
                        source_id="src_1",
                        run_id="run_1",
                        record_key=f"C-{i:03d}",
                        kind="changed",
                        changed_fields=["title"],
                        before={"title": "old"},
                        after={"title": "new"},
                        created_at=t_run1,
                    )
                )
            for i in range(15):
                events.append(
                    ChangeEvent(
                        event_id=f"evt_gone_{i:03d}",
                        source_id="src_1",
                        run_id="run_1",
                        record_key=f"G-{i:03d}",
                        kind="gone",
                        before={"id": f"G-{i:03d}"},
                        created_at=t_run1,
                    )
                )
            # Quarantined events & non-record kinds at t_run1 MUST be excluded.
            events.extend(
                [
                    ChangeEvent(
                        event_id="evt_q_new",
                        source_id="src_1",
                        run_id="run_1",
                        record_key="Q-1",
                        kind="new",
                        quarantined=True,
                        created_at=t_run1,
                    ),
                    ChangeEvent(
                        event_id="evt_bulk",
                        source_id="src_1",
                        run_id="run_1",
                        record_key=None,
                        kind="bulk_summary",
                        after={"count": 60},
                        created_at=t_run1,
                    ),
                    ChangeEvent(
                        event_id="evt_incident",
                        source_id="src_1",
                        run_id="run_1",
                        record_key=None,
                        kind="incident",
                        quarantined=False,
                        created_at=t_run1,
                    ),
                    # Earlier run events MUST be excluded.
                    ChangeEvent(
                        event_id="evt_old",
                        source_id="src_1",
                        run_id="run_1",
                        record_key="OLD-1",
                        kind="new",
                        created_at=t_prev,
                    ),
                    # Another source's event at exact same timestamp MUST be excluded.
                    ChangeEvent(
                        event_id="evt_other_src",
                        source_id="src_2",
                        run_id="run_2",
                        record_key="OTH-1",
                        kind="new",
                        created_at=t_run1,
                    ),
                    # Timestamp containing only quarantined / incident events.
                    ChangeEvent(
                        event_id="evt_only_q",
                        source_id="src_1",
                        run_id="run_1",
                        record_key="Q-ONLY",
                        kind="new",
                        quarantined=True,
                        created_at=t_quarantined_only,
                    ),
                ]
            )
            ChangeEventRepository.insert_many(conn, events)

        await db.run(_seed)

        def _verify(conn: sqlite3.Connection) -> None:
            summary = ChangeEventRepository.latest_run_summary(conn, "src_1", last_run_at=t_run1)
            assert summary == LatestRunEventSummary(
                new_count=25,
                changed_count=20,
                gone_count=15,
                created_at=t_run1,
            )

            # Equivalent offset-aware timestamp normalizes to UTC and matches cleanly.
            t_run1_plus3 = t_run1.astimezone(timezone(timedelta(hours=3)))
            assert (
                ChangeEventRepository.latest_run_summary(conn, "src_1", last_run_at=t_run1_plus3)
                == summary
            )

            # C1: None last_run_at, advanced last_run_at, or quarantined-only run -> None.
            assert ChangeEventRepository.latest_run_summary(conn, "src_1", last_run_at=None) is None
            assert (
                ChangeEventRepository.latest_run_summary(conn, "src_1", last_run_at=t_run2) is None
            )
            assert (
                ChangeEventRepository.latest_run_summary(
                    conn, "src_1", last_run_at=t_quarantined_only
                )
                is None
            )

        await db.run(_verify)
    finally:
        await db.close()


async def test_sweep_stale_running_aligns_source_last_run_at(tmp_path: Path) -> None:
    """sweep_stale_running aligns affected sources.last_run_at so C1 clears stale banners (m11)."""
    db = Database(tmp_path / "sweep_align.db")
    await db.initialize()
    try:
        t0 = _BASE_TS
        t1 = t0 + timedelta(minutes=5)
        t2 = t0 + timedelta(minutes=10)
        sweep_at = t0 + timedelta(minutes=15)
        future_updated = t0 + timedelta(minutes=30)

        def _seed(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(
                conn,
                _make_source("src_crashed", last_run_at=t1, created_at=t0, updated_at=t1),
            )
            SourceRepository.insert(
                conn,
                _make_source(
                    "src_future_upd",
                    last_run_at=t1,
                    created_at=t0,
                    updated_at=future_updated,
                ),
            )
            SourceRepository.insert(
                conn,
                _make_source(
                    "src_future_last_run",
                    last_run_at=future_updated,
                    created_at=t0,
                    updated_at=future_updated,
                ),
            )
            SourceRepository.insert(
                conn,
                _make_source("src_null_last_run", last_run_at=None, created_at=t0, updated_at=t0),
            )
            SourceRepository.insert(
                conn,
                _make_source("src_untouched", last_run_at=t1, created_at=t0, updated_at=t1),
            )
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_ok_prev",
                    source_id="src_crashed",
                    spec_version=1,
                    status="ok",
                    started_at=t0,
                    finished_at=t1,
                    duration_ms=1000.0,
                ),
            )
            ChangeEventRepository.insert(
                conn,
                ChangeEvent(
                    event_id="evt_prev_1",
                    source_id="src_crashed",
                    run_id="run_ok_prev",
                    record_key="SCH-1",
                    kind="new",
                    after={"id": "SCH-1"},
                    created_at=t1,
                ),
            )
            # Stale running runs on 4 sources; none on src_untouched.
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_stale_crashed",
                    source_id="src_crashed",
                    spec_version=1,
                    status="running",
                    started_at=t2,
                ),
            )
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_stale_future_upd",
                    source_id="src_future_upd",
                    spec_version=1,
                    status="running",
                    started_at=t2,
                ),
            )
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_stale_future_last_run",
                    source_id="src_future_last_run",
                    spec_version=1,
                    status="running",
                    started_at=t2,
                ),
            )
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_stale_null_last_run",
                    source_id="src_null_last_run",
                    spec_version=1,
                    status="running",
                    started_at=t2,
                ),
            )
            # Also confirm RunRow accepts 'sandbox_unavailable' and round-trips to RunResult.
            sandbox_run = RunRow(
                run_id="run_sandbox_down",
                source_id="src_untouched",
                spec_version=1,
                status="sandbox_unavailable",
                started_at=t0,
                finished_at=t1,
                duration_ms=50.0,
                error_message="Docker daemon unreachable",
            )
            RunRepository.insert(conn, sandbox_run)
            loaded_sbx = RunRepository.get(conn, "run_sandbox_down")
            assert loaded_sbx == sandbox_run
            result_sbx = loaded_sbx.to_run_result()
            assert isinstance(result_sbx, RunResult)
            assert result_sbx.status == "sandbox_unavailable"

        await db.run(_seed)

        def _sweep_and_check(conn: sqlite3.Connection) -> None:
            # Before sweep, stale summary still matches t1.
            pre_src = SourceRepository.get(conn, "src_crashed")
            assert pre_src is not None
            assert (
                ChangeEventRepository.latest_run_summary(
                    conn, "src_crashed", last_run_at=pre_src.last_run_at
                )
                is not None
            )

            swept = RunRepository.sweep_stale_running(conn, finished_at=sweep_at)
            assert swept == 4

            crashed_after = SourceRepository.get(conn, "src_crashed")
            assert crashed_after is not None
            assert crashed_after.last_run_at == sweep_at
            assert crashed_after.updated_at == sweep_at
            # C1: latest_run_summary now clears because last_run_at moved past t1!
            assert (
                ChangeEventRepository.latest_run_summary(
                    conn, "src_crashed", last_run_at=crashed_after.last_run_at
                )
                is None
            )

            # updated_at monotonic guard: future updated_at is NOT regressed.
            future_after = SourceRepository.get(conn, "src_future_upd")
            assert future_after is not None
            assert future_after.last_run_at == sweep_at
            assert future_after.updated_at == future_updated

            # last_run_at monotonic guard: future last_run_at > sweep_at is preserved.
            future_last_after = SourceRepository.get(conn, "src_future_last_run")
            assert future_last_after is not None
            assert future_last_after.last_run_at == future_updated
            assert future_last_after.updated_at == future_updated

            # NULL last_run_at advances cleanly to sweep_at.
            null_last_after = SourceRepository.get(conn, "src_null_last_run")
            assert null_last_after is not None
            assert null_last_after.last_run_at == sweep_at
            assert null_last_after.updated_at == sweep_at

            # Untouched source keeps original last_run_at and updated_at.
            untouched_after = SourceRepository.get(conn, "src_untouched")
            assert untouched_after is not None
            assert untouched_after.last_run_at == t1
            assert untouched_after.updated_at == t1

        await db.run(_sweep_and_check)
    finally:
        await db.close()


async def test_explore_session_repository_crud_running_check_and_sweep(tmp_path: Path) -> None:
    """ExploreSessionRepository handles CRUD, nullable active_spec_version, running guard, sweep."""
    # SourceRow validates seed_url strictly as absolute http(s) URL.
    for bad_url in ("", "   ", "/relative", "javascript:alert(1)", "ftp://example.org/a"):
        with pytest.raises(ValidationError):
            SourceRow(
                source_id="src_bad_url",
                name="Bad",
                seed_url=bad_url,
                created_at=_BASE_TS,
                updated_at=_BASE_TS,
            )

    db = Database(tmp_path / "explore_sessions.db")
    await db.initialize()
    try:
        t0 = _BASE_TS
        t1 = t0 + timedelta(seconds=30)
        t2 = t0 + timedelta(minutes=2)
        sweep_at = t0 + timedelta(minutes=5)
        spec = _make_spec(version=1)

        def _exercise(conn: sqlite3.Connection) -> None:
            # Brand-new exploring source has active_spec_version=None & schema_locked=False.
            src_new = _make_source(
                "src_new",
                active_spec_version=None,
                graduation_state="exploring",
                schema_locked=False,
                created_at=t0,
            )
            SourceRepository.insert(conn, src_new)
            loaded_src = SourceRepository.get(conn, "src_new")
            assert loaded_src == src_new
            assert loaded_src is not None
            assert loaded_src.active_spec_version is None
            assert loaded_src.schema_locked is False
            assert loaded_src.probation_verified_runs == 0
            assert loaded_src.probation_required_runs == 2
            assert SourceSpecRepository.get_active(conn, "src_new") is None

            SourceRepository.insert(
                conn,
                _make_source(
                    "src_second",
                    active_spec_version=None,
                    graduation_state="exploring",
                    created_at=t0,
                ),
            )
            SnapshotRepository.insert(conn, _make_bundle("bnd_exp", "src_new", fetched_at=t0))

            assert ExploreSessionRepository.has_any_running(conn) is False
            assert ExploreSessionRepository.latest_for_source(conn, "src_new") is None

            sess_1 = ExploreSessionRow(
                session_id="exp_01",
                source_id="src_new",
                state="running",
                goal="Track scholarship titles and deadlines",
                seed_url="https://example.org/grants",
                confirm_schema_reset=False,
                created_at=t0,
                updated_at=t0,
            )
            ExploreSessionRepository.insert(conn, sess_1)
            assert ExploreSessionRepository.has_any_running(conn) is True
            assert ExploreSessionRepository.get(conn, "exp_01") == sess_1
            assert ExploreSessionRepository.latest_for_source(conn, "src_new") == sess_1

            # Transition sess_1 to awaiting_approval with candidate spec, preview, and trace.
            sess_awaiting = sess_1.model_copy(
                update={
                    "state": "awaiting_approval",
                    "snapshot_bundle_id": "bnd_exp",
                    "target_schema": spec.record_schema,
                    "target_record_key": ["id"],
                    "candidate_spec": spec,
                    "preview_records": [{"id": "SCH-1", "title": "Merit Grant"}],
                    "preview_record_count": 1,
                    "turns_used": 3,
                    "total_tokens": 4200,
                    "duration_ms": 12_345.0,
                    "explorer_model": "openrouter/model-a:free",
                    "trace": [
                        {"turn": 1, "action": "inspect"},
                        {"turn": 2, "action": "propose_spec"},
                        {"turn": 3, "action": "finish"},
                    ],
                    "updated_at": t1,
                    "finished_at": t1,
                }
            )
            ExploreSessionRepository.update(conn, sess_awaiting)
            assert ExploreSessionRepository.has_any_running(conn) is False
            assert ExploreSessionRepository.get(conn, "exp_01") == sess_awaiting

            # Missing session update raises LookupError.
            with pytest.raises(LookupError):
                ExploreSessionRepository.update(
                    conn,
                    sess_1.model_copy(update={"session_id": "exp_missing"}),
                )

            # Second session left in 'running' state is swept to 'failed'.
            sess_stale = ExploreSessionRow(
                session_id="exp_02",
                source_id="src_second",
                state="running",
                seed_url="https://example.org/grants",
                created_at=t2,
                updated_at=t2,
            )
            ExploreSessionRepository.insert(conn, sess_stale)
            assert ExploreSessionRepository.has_any_running(conn) is True

            swept = ExploreSessionRepository.sweep_stale_running(conn, finished_at=sweep_at)
            assert swept == 1
            assert ExploreSessionRepository.has_any_running(conn) is False
            assert ExploreSessionRepository.sweep_stale_running(conn, sweep_at) == 0

            swept_row = ExploreSessionRepository.get(conn, "exp_02")
            assert swept_row is not None
            assert swept_row.state == "failed"
            assert swept_row.failure_reason is not None and swept_row.failure_reason.strip() != ""
            assert swept_row.finished_at == sweep_at
            assert swept_row.updated_at == sweep_at
            assert swept_row.duration_ms == pytest.approx(180_000.0)

            # Prior awaiting_approval session remains completely untouched.
            assert ExploreSessionRepository.get(conn, "exp_01") == sess_awaiting

        await db.run(_exercise)
    finally:
        await db.close()


async def test_snapshot_pin_and_source_delete(tmp_path: Path) -> None:
    """SnapshotRepository.pin/list_bundle_ids_for_source and SourceRepository.delete cascade."""
    db = Database(tmp_path / "pin_delete.db")
    await db.initialize()
    try:
        t0 = _BASE_TS
        t1 = t0 + timedelta(minutes=1)
        t2 = t0 + timedelta(minutes=2)

        def _exercise(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(
                conn,
                _make_source("src_del", active_spec_version=None, created_at=t0),
            )
            SourceRepository.insert(
                conn,
                _make_source("src_keep", active_spec_version=None, created_at=t0),
            )
            SnapshotRepository.insert(conn, _make_bundle("bnd_1", "src_del", fetched_at=t0))
            SnapshotRepository.insert(conn, _make_bundle("bnd_2", "src_del", fetched_at=t1))
            SnapshotRepository.insert(conn, _make_bundle("bnd_3", "src_del", fetched_at=t2))
            SnapshotRepository.insert(conn, _make_bundle("bnd_keep", "src_keep", fetched_at=t0))

            ExploreSessionRepository.insert(
                conn,
                ExploreSessionRow(
                    session_id="exp_del",
                    source_id="src_del",
                    state="failed",
                    seed_url="https://example.org/grants",
                    snapshot_bundle_id="bnd_1",
                    failure_reason="Fetch failed",
                    created_at=t0,
                    updated_at=t1,
                    finished_at=t1,
                ),
            )
            ProbationVerificationRepository.insert(
                conn,
                ProbationVerificationRow(
                    verification_id="pv_del",
                    source_id="src_del",
                    spec_version=1,
                    bundle_id="bnd_1",
                    record_set_fingerprint="fp_x",
                    outcome="verified",
                    created_at=t1,
                ),
            )

            assert SnapshotRepository.pin(conn, "bnd_1") is True
            assert SnapshotRepository.pin(conn, "bnd_missing") is False
            pinned_row = SnapshotRepository.get(conn, "bnd_1")
            assert pinned_row is not None and pinned_row.pinned is True

            assert SnapshotRepository.list_bundle_ids_for_source(conn, "src_del") == [
                "bnd_3",
                "bnd_2",
                "bnd_1",
            ]
            assert SnapshotRepository.list_bundle_ids_for_source(conn, "src_keep") == ["bnd_keep"]

            # Delete src_del cascades cleanly across all child tables, leaving src_keep intact.
            assert SourceRepository.delete(conn, "src_del") is True
            assert SourceRepository.delete(conn, "src_del") is False
            assert SourceRepository.get(conn, "src_del") is None
            assert SnapshotRepository.list_bundle_ids_for_source(conn, "src_del") == []
            assert ExploreSessionRepository.get(conn, "exp_del") is None
            assert ProbationVerificationRepository.list_for_source(conn, "src_del") == []

            assert SourceRepository.get(conn, "src_keep") is not None
            assert SnapshotRepository.list_bundle_ids_for_source(conn, "src_keep") == ["bnd_keep"]

        await db.run(_exercise)
    finally:
        await db.close()


def test_records_follow_page_order_across_runs_and_pagination(tmp_path: Path) -> None:
    """Records list in extraction (page) order; gone rows keep their last position."""
    from faren.records.diff import compute_record_diff
    from faren.storage.db import open_connection, run_migrations

    schema = _make_spec().record_schema
    conn = open_connection(tmp_path / "order.db")
    try:
        run_migrations(conn)
        SourceRepository.insert(conn, _make_source("src_1"))

        def _rec(key: str) -> tuple[str, dict[str, Any]]:
            return key, {"title": f"T {key}"}

        first = compute_record_diff(
            [],
            [_rec("C"), _rec("A"), _rec("B")],
            schema=schema,
            source_id="src_1",
            run_id="run_1",
            now=_BASE_TS,
            baseline_established=False,
        )
        RecordRepository.upsert_many(conn, "src_1", first.next_records)
        page = RecordRepository.list_paginated(conn, "src_1", limit=10)
        assert [r.record_key for r in page.items] == ["C", "A", "B"]

        previous = RecordRepository.list_all(conn, "src_1")
        second = compute_record_diff(
            previous,
            [_rec("D"), _rec("B"), _rec("C")],
            schema=schema,
            source_id="src_1",
            run_id="run_2",
            now=_BASE_TS + timedelta(minutes=5),
            baseline_established=True,
        )
        RecordRepository.upsert_many(conn, "src_1", second.next_records)

        p1 = RecordRepository.list_paginated(conn, "src_1", limit=2)
        assert [r.record_key for r in p1.items] == ["D", "B"]
        assert p1.next_cursor is not None
        p2 = RecordRepository.list_paginated(conn, "src_1", limit=2, cursor=p1.next_cursor)
        assert [r.record_key for r in p2.items] == ["C", "A"]
        assert [r.status for r in p2.items] == ["active", "gone"]
        assert p2.next_cursor is None

        # A caller without a position keeps the stored page order.
        untouched = RecordRepository.get(conn, "src_1", "D")
        assert untouched is not None
        RecordRepository.upsert_many(
            conn, "src_1", [untouched.model_copy(update={"position": None})]
        )
        again = RecordRepository.get(conn, "src_1", "D")
        assert again is not None and again.position == 0
    finally:
        conn.close()
