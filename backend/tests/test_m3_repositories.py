"""TDD tests for M3 repositories (Radar, RadarBrief, Alert, Feedback), retention pruning, and C8/m9.

Covers Task 1b requirements:
- RadarRow, RadarStats, RadarRepository (CRUD + get_stats_map)
- RadarBriefRow, RadarBriefRepository (insert/get/get_by_run_id/finalize_pending/delete_by_ids/
  list_pending/list_page with keyset cursor/get_latest_for_source/prune_older_than)
- AlertRow, AlertRepository (insert/get/list_page with keyset cursor/count_unread/mark_read/
  mark_all_read/prune_older_than)
- FeedbackRow, FeedbackRepository (upsert preserving feedback_id & created_at/get/
  get_by_source_and_key/list_for_source/list_all/delete_by_id/delete_for_source)
- ProbationVerificationRepository.count_inconclusive_for_day (C8) &
  is_latest_unchanged_skipped (m9)
- Top-level exports in faren.storage
"""

from __future__ import annotations

import base64
import json
import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

import faren.storage as storage_pkg
from faren.radar.models import ChangeEvent
from faren.storage import (
    AlertRepository,
    AlertRow,
    AlertSeverity,
    BriefStatus,
    ChangeEventRepository,
    Database,
    FeedbackRepository,
    FeedbackRow,
    FeedbackVote,
    InvalidCursorError,
    ProbationVerificationRepository,
    ProbationVerificationRow,
    RadarBriefRepository,
    RadarBriefRow,
    RadarRepository,
    RadarRow,
    RadarStats,
    RadarStatus,
    RunRepository,
    RunRow,
    SourceRepository,
    SourceRow,
    decode_alert_cursor,
    decode_radar_brief_cursor,
    encode_alert_cursor,
    encode_change_event_cursor,
    encode_radar_brief_cursor,
    encode_record_cursor,
)

_T0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
_T1 = _T0 + timedelta(minutes=5)
_T2 = _T0 + timedelta(minutes=10)
_T3 = _T0 + timedelta(minutes=15)
_T4 = _T0 + timedelta(minutes=20)


def _b64url_json(payload: object) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _make_source(
    source_id: str,
    *,
    name: str = "Grants",
    radar_id: str | None = None,
    created_at: datetime = _T0,
) -> SourceRow:
    return SourceRow(
        source_id=source_id,
        name=name,
        seed_url=f"https://example.org/{source_id}",
        active_spec_version=1,
        graduation_state="scripted",
        health_state="healthy",
        baseline_established=True,
        schema_locked=True,
        probation_verified_runs=2,
        probation_required_runs=2,
        radar_id=radar_id,
        created_at=created_at,
        updated_at=created_at,
    )


def _make_run(
    run_id: str,
    source_id: str,
    *,
    started_at: datetime = _T0,
) -> RunRow:
    return RunRow(
        run_id=run_id,
        source_id=source_id,
        spec_version=1,
        status="ok",
        started_at=started_at,
        finished_at=started_at + timedelta(seconds=1),
        duration_ms=1000.0,
    )


def test_storage_exports_all_m3_repositories_rows_types_and_cursors() -> None:
    """All M3 rows, repositories, type aliases, and cursor helpers are exported by faren.storage."""
    expected = {
        "AlertRepository",
        "AlertRow",
        "AlertSeverity",
        "BriefStatus",
        "FeedbackRepository",
        "FeedbackRow",
        "FeedbackVote",
        "RadarBriefRepository",
        "RadarBriefRow",
        "RadarRepository",
        "RadarRow",
        "RadarStats",
        "RadarStatus",
        "decode_alert_cursor",
        "decode_radar_brief_cursor",
        "encode_alert_cursor",
        "encode_radar_brief_cursor",
    }
    assert expected.issubset(set(storage_pkg.__all__))
    # Sanity-check type aliases exist at runtime.
    assert RadarStatus is not None
    assert BriefStatus is not None
    assert AlertSeverity is not None
    assert FeedbackVote is not None


async def test_radar_row_validation_crud_and_stats_map(tmp_path: Path) -> None:
    """RadarRow validation, RadarRepository CRUD, ordering, and RadarStats aggregation."""
    # Validation checks on RadarRow.
    valid = RadarRow(
        radar_id="rad_1",
        name="Burslar",
        description="Akademik burs takibi",
        status="active",
        created_at=_T0,
        updated_at=_T0,
    )
    assert valid.status == "active"
    assert valid.description == "Akademik burs takibi"

    # Defaults work cleanly.
    defaults_only = RadarRow(
        radar_id="rad_def",
        name="x" * 120,
        created_at=_T0,
        updated_at=_T0,
    )
    assert defaults_only.description == ""
    assert defaults_only.status == "active"

    # Boundary description=500 passes; 501 fails.
    assert (
        len(
            RadarRow(
                radar_id="rad_desc",
                name="Desc",
                description="d" * 500,
                created_at=_T0,
                updated_at=_T0,
            ).description
        )
        == 500
    )

    for bad_kwargs in (
        {"radar_id": "   ", "name": "Ok", "created_at": _T0, "updated_at": _T0},
        {"radar_id": "rad_x", "name": "   ", "created_at": _T0, "updated_at": _T0},
        {"radar_id": "rad_x", "name": "n" * 121, "created_at": _T0, "updated_at": _T0},
        {
            "radar_id": "rad_x",
            "name": "Ok",
            "description": "d" * 501,
            "created_at": _T0,
            "updated_at": _T0,
        },
        {
            "radar_id": "rad_x",
            "name": "Ok",
            "status": "archived",
            "created_at": _T0,
            "updated_at": _T0,
        },
        {"radar_id": "rad_x", "name": "Ok", "created_at": _T1, "updated_at": _T0},
        {
            "radar_id": "rad_x",
            "name": "Ok",
            "created_at": datetime(2026, 12, 11, 10, 0, 0),
            "updated_at": _T0,
        },
    ):
        with pytest.raises(ValidationError):
            RadarRow.model_validate(bad_kwargs)

    # RadarStats rejects bools and negative counts.
    with pytest.raises(ValidationError):
        RadarStats.model_validate({"member_count": True, "unread_alert_count": 0})
    with pytest.raises(ValidationError):
        RadarStats.model_validate({"member_count": 0, "unread_alert_count": -1})

    db = Database(tmp_path / "radars.db")
    await db.initialize()
    try:

        def _exercise(conn: sqlite3.Connection) -> None:
            assert RadarRepository.list_all(conn) == []
            assert RadarRepository.get_stats_map(conn) == {}
            assert RadarRepository.get(conn, "rad_missing") is None
            assert RadarRepository.delete(conn, "rad_missing") is False

            # Insert radars with tie on created_at to verify (created_at ASC, radar_id ASC).
            r_b = RadarRow(radar_id="rad_b", name="Beta", created_at=_T0, updated_at=_T0)
            r_a = RadarRow(radar_id="rad_a", name="Alpha", created_at=_T0, updated_at=_T0)
            r_c = RadarRow(
                radar_id="rad_c",
                name="Gamma",
                description="Paused radar",
                status="paused",
                created_at=_T1,
                updated_at=_T1,
            )
            RadarRepository.insert(conn, r_b)
            RadarRepository.insert(conn, r_a)
            RadarRepository.insert(conn, r_c)

            assert RadarRepository.get(conn, "rad_a") == r_a
            assert [r.radar_id for r in RadarRepository.list_all(conn)] == [
                "rad_a",
                "rad_b",
                "rad_c",
            ]

            # Insert duplicate radar_id raises IntegrityError.
            with pytest.raises(sqlite3.IntegrityError):
                RadarRepository.insert(conn, r_a)

            # Update existing radar succeeds; missing raises LookupError.
            r_a_updated = r_a.model_copy(
                update={"name": "Alpha Updated", "description": "New desc", "updated_at": _T2}
            )
            assert RadarRepository.update(conn, r_a_updated) == r_a_updated
            assert RadarRepository.get(conn, "rad_a") == r_a_updated
            with pytest.raises(LookupError):
                RadarRepository.update(
                    conn,
                    RadarRow(radar_id="rad_nope", name="Nope", created_at=_T0, updated_at=_T0),
                )

            # Attach sources, briefs (including pending & finalized tie), and read/unread alerts.
            SourceRepository.insert(conn, _make_source("src_1", radar_id="rad_a"))
            SourceRepository.insert(conn, _make_source("src_2", radar_id="rad_a"))
            SourceRepository.insert(conn, _make_source("src_3", radar_id="rad_b"))
            SourceRepository.insert(conn, _make_source("src_standalone", radar_id=None))

            # rad_a briefs: older 'ok', newer 'fallback_host', tie-breaker 'ok' at same ts,
            # and an EVEN NEWER 'pending' brief that MUST be ignored by get_stats_map!
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="brf_a_1",
                    radar_id="rad_a",
                    source_id="src_1",
                    headline="Older headline",
                    summary="Older summary",
                    status="ok",
                    created_at=_T0,
                ),
            )
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="brf_a_2",
                    radar_id="rad_a",
                    source_id=None,
                    headline="Tie lower ID",
                    summary="Lower ID",
                    status="fallback_host",
                    created_at=_T2,
                ),
            )
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="brf_a_9",
                    radar_id="rad_a",
                    source_id=None,
                    headline="Winning latest finalized",
                    summary="Higher ID wins tie",
                    status="ok",
                    created_at=_T2,
                ),
            )
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="brf_a_pending",
                    radar_id="rad_a",
                    source_id="src_2",
                    headline="",
                    summary="",
                    status="pending",
                    created_at=_T4,
                ),
            )
            # rad_b has ONLY a pending brief -> latest_brief_* must stay None!
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="brf_b_pending",
                    radar_id="rad_b",
                    source_id="src_3",
                    status="pending",
                    created_at=_T3,
                ),
            )

            # Alerts: 2 unread + 1 read for rad_a; 1 unread for standalone (ignored by radar map).
            AlertRepository.insert(
                conn,
                AlertRow(
                    alert_id="al_a_1",
                    brief_id="brf_a_1",
                    radar_id="rad_a",
                    source_id="src_1",
                    severity="high",
                    title="Alert 1",
                    body="Body 1",
                    read_at=None,
                    created_at=_T1,
                ),
            )
            AlertRepository.insert(
                conn,
                AlertRow(
                    alert_id="al_a_2",
                    brief_id="brf_a_9",
                    radar_id="rad_a",
                    source_id=None,
                    severity="medium",
                    title="Alert 2",
                    body="Body 2",
                    read_at=None,
                    created_at=_T2,
                ),
            )
            AlertRepository.insert(
                conn,
                AlertRow(
                    alert_id="al_a_read",
                    brief_id="brf_a_1",
                    radar_id="rad_a",
                    source_id="src_1",
                    severity="low",
                    title="Already read",
                    body="Body 3",
                    read_at=_T3,
                    created_at=_T1,
                ),
            )
            AlertRepository.insert(
                conn,
                AlertRow(
                    alert_id="al_standalone",
                    radar_id=None,
                    source_id="src_standalone",
                    severity="low",
                    title="Standalone",
                    body="Standalone body",
                    read_at=None,
                    created_at=_T2,
                ),
            )

            stats = RadarRepository.get_stats_map(conn)
            assert set(stats.keys()) == {"rad_a", "rad_b", "rad_c"}
            assert stats["rad_a"] == RadarStats(
                member_count=2,
                unread_alert_count=2,
                latest_brief_at=_T2,
                latest_brief_headline="Winning latest finalized",
            )
            assert stats["rad_b"] == RadarStats(
                member_count=1,
                unread_alert_count=0,
                latest_brief_at=None,
                latest_brief_headline=None,
            )
            assert stats["rad_c"] == RadarStats(
                member_count=0,
                unread_alert_count=0,
                latest_brief_at=None,
                latest_brief_headline=None,
            )

            # Delete rad_a detaches members and removes rad_a cleanly.
            assert RadarRepository.delete(conn, "rad_a") is True
            assert RadarRepository.delete(conn, "rad_a") is False
            assert RadarRepository.get(conn, "rad_a") is None
            assert set(RadarRepository.get_stats_map(conn).keys()) == {"rad_b", "rad_c"}
            detached = SourceRepository.get(conn, "src_1")
            assert detached is not None and detached.radar_id is None

        await db.run(_exercise)
    finally:
        await db.close()


async def test_radar_brief_repository_lifecycle_pagination_latest_and_pruning(
    tmp_path: Path,
) -> None:
    """RadarBriefRow validation, finalize_pending race guard, delete_by_ids, cursors, latest, prune."""  # noqa: E501
    # Validation: requires at least one of radar_id or source_id; rejects bools / negatives.
    with pytest.raises(ValidationError):
        RadarBriefRow(brief_id="brf_bad", radar_id=None, source_id=None, created_at=_T0)
    with pytest.raises(ValidationError):
        RadarBriefRow(brief_id="   ", source_id="src_1", created_at=_T0)
    with pytest.raises(ValidationError):
        RadarBriefRow.model_validate(
            {"brief_id": "b", "source_id": "src_1", "llm_calls": True, "created_at": _T0}
        )
    with pytest.raises(ValidationError):
        RadarBriefRow.model_validate(
            {"brief_id": "b", "source_id": "src_1", "total_tokens": -1, "created_at": _T0}
        )

    # Cursor round-trip and malformed cursor rejection.
    cur = encode_radar_brief_cursor(created_at=_T1, brief_id="brf_1")
    assert decode_radar_brief_cursor(cur) == (_T1, "brf_1")

    wrong_type_cursors = [
        "",
        "!!!invalid!!!",
        _b64url_json({"v": 2, "t": "radar_briefs", "c": "2026-12-11T10:05:00.000000Z", "b": "x"}),
        _b64url_json({"v": 1, "t": "alerts", "c": "2026-12-11T10:05:00.000000Z", "b": "x"}),
        _b64url_json({"v": 1, "t": "radar_briefs", "c": "2026-12-11T10:05:00Z", "b": "x"}),
        encode_alert_cursor(created_at=_T1, alert_id="al_1"),
        encode_change_event_cursor(created_at=_T1, event_id="evt_1"),
        encode_record_cursor("KEY-1"),
    ]
    for bad_cur in wrong_type_cursors:
        with pytest.raises(InvalidCursorError):
            decode_radar_brief_cursor(bad_cur)

    db = Database(tmp_path / "briefs.db")
    await db.initialize()
    try:

        def _exercise(conn: sqlite3.Connection) -> None:
            RadarRepository.insert(
                conn, RadarRow(radar_id="rad_1", name="Radar 1", created_at=_T0, updated_at=_T0)
            )
            SourceRepository.insert(conn, _make_source("src_1", radar_id="rad_1"))
            SourceRepository.insert(conn, _make_source("src_2", radar_id="rad_1"))
            SourceRepository.insert(conn, _make_source("src_3", radar_id=None))
            RunRepository.insert(conn, _make_run("run_1", "src_1", started_at=_T0))
            RunRepository.insert(conn, _make_run("run_2", "src_2", started_at=_T1))

            # 1. Insert pending brief bound to run_1 and retrieve via get & get_by_run_id.
            p1 = RadarBriefRow(
                brief_id="brf_p1",
                radar_id="rad_1",
                source_id="src_1",
                run_id="run_1",
                source_ids=["src_1"],
                change_event_ids=["evt_1"],
                status="pending",
                created_at=_T0,
            )
            p2 = RadarBriefRow(
                brief_id="brf_p2",
                radar_id="rad_1",
                source_id="src_2",
                run_id="run_2",
                source_ids=["src_2"],
                change_event_ids=["evt_2"],
                status="pending",
                created_at=_T1,
            )
            RadarBriefRepository.insert(conn, p1)
            RadarBriefRepository.insert(conn, p2)

            assert RadarBriefRepository.get(conn, "brf_p1") == p1
            assert RadarBriefRepository.get_by_run_id(conn, "run_1") == p1
            assert RadarBriefRepository.get_by_run_id(conn, "run_missing") is None

            # list_pending returns oldest-first (created_at ASC, brief_id ASC) for startup recovery.
            p_tie = RadarBriefRow(
                brief_id="brf_p0_tie",
                radar_id="rad_1",
                source_id="src_3",
                status="pending",
                created_at=_T0,
            )
            RadarBriefRepository.insert(conn, p_tie)
            assert [b.brief_id for b in RadarBriefRepository.list_pending(conn)] == [
                "brf_p0_tie",
                "brf_p1",
                "brf_p2",
            ]
            assert [b.brief_id for b in RadarBriefRepository.list_pending(conn, limit=1)] == [
                "brf_p0_tie"
            ]
            # Finalize p_tie to fallback_host with analyst_model=None.
            fallback_done = RadarBriefRepository.finalize_pending(
                conn,
                "brf_p0_tie",
                status="fallback_host",
                headline="Otomatik özet",
                summary="Host özeti",
                items=[],
                source_ids=["src_3"],
                analyst_model=None,
                llm_calls=0,
                total_tokens=0,
            )
            assert fallback_done is not None
            assert fallback_done.status == "fallback_host"
            assert fallback_done.analyst_model is None
            assert RadarBriefRepository.delete_by_ids(conn, ["brf_p0_tie"]) == 1

            # 2. finalize_pending atomically transitions pending -> ok ONCE; second call -> None!
            finalized = RadarBriefRepository.finalize_pending(
                conn,
                "brf_p1",
                status="ok",
                headline="2 yeni burs açıldı",
                summary="Özet metni",
                items=[{"record_key": "K1", "priority": "high", "score": 0.9}],
                source_ids=["src_1"],
                analyst_model="openrouter/test-model:free",
                llm_calls=1,
                total_tokens=450,
            )
            assert finalized is not None
            assert finalized.status == "ok"
            assert finalized.headline == "2 yeni burs açıldı"
            assert finalized.summary == "Özet metni"
            assert finalized.items == [{"record_key": "K1", "priority": "high", "score": 0.9}]
            assert finalized.analyst_model == "openrouter/test-model:free"
            assert finalized.llm_calls == 1
            assert finalized.total_tokens == 450
            assert finalized.change_event_ids == ["evt_1"]

            # Double-finalize race guard returns None without mutating persisted row!
            second_attempt = RadarBriefRepository.finalize_pending(
                conn,
                "brf_p1",
                status="fallback_host",
                headline="Should not overwrite",
                summary="Nope",
                items=[],
                source_ids=["src_1"],
                analyst_model=None,
                llm_calls=0,
                total_tokens=0,
            )
            assert second_attempt is None
            assert RadarBriefRepository.get(conn, "brf_p1") == finalized

            # Missing brief_id returns None.
            assert (
                RadarBriefRepository.finalize_pending(
                    conn,
                    "brf_missing",
                    status="fallback_host",
                    headline="H",
                    summary="S",
                    items=[],
                    source_ids=[],
                    analyst_model=None,
                    llm_calls=0,
                    total_tokens=0,
                )
                is None
            )

            # Invalid finalize_pending inputs raise ValueError.
            with pytest.raises(ValueError):
                RadarBriefRepository.finalize_pending(
                    conn,
                    "brf_p2",
                    status="pending",  # type: ignore[arg-type]
                    headline="H",
                    summary="S",
                    items=[],
                    source_ids=[],
                    analyst_model=None,
                    llm_calls=0,
                    total_tokens=0,
                )
            with pytest.raises(ValueError):
                RadarBriefRepository.finalize_pending(
                    conn,
                    "brf_p2",
                    status="ok",
                    headline="H",
                    summary="S",
                    items=[],
                    source_ids=[],
                    analyst_model=None,
                    llm_calls=True,
                    total_tokens=0,
                )

            # 3. delete_by_ids atomically deletes specified pending rows (n2 batch consolidation).
            p_batch_a = RadarBriefRow(
                brief_id="brf_del_a",
                radar_id="rad_1",
                source_id="src_1",
                status="pending",
                created_at=_T2,
            )
            p_batch_b = RadarBriefRow(
                brief_id="brf_del_b",
                radar_id="rad_1",
                source_id="src_2",
                status="pending",
                created_at=_T2,
            )
            RadarBriefRepository.insert(conn, p_batch_a)
            RadarBriefRepository.insert(conn, p_batch_b)
            assert RadarBriefRepository.delete_by_ids(conn, []) == 0
            assert (
                RadarBriefRepository.delete_by_ids(
                    conn, ["brf_del_a", "brf_del_a", "brf_del_b", "brf_nonexistent"]
                )
                == 2
            )
            assert RadarBriefRepository.get(conn, "brf_del_a") is None
            assert RadarBriefRepository.get(conn, "brf_del_b") is None

            # 4. get_latest_for_source prefers finalized over pending, falls back to pending if only
            #    pending exists, and matches radar_id when provided.
            # src_2 currently has ONLY pending brf_p2 -> without radar_id returns brf_p2;
            # WITH radar_id="rad_1" prefers finalized brf_p1 over newer pending brf_p2!
            latest_s2_only = RadarBriefRepository.get_latest_for_source(conn, "src_2")
            assert latest_s2_only is not None and latest_s2_only.brief_id == "brf_p2"
            latest_s2_with_radar = RadarBriefRepository.get_latest_for_source(
                conn, "src_2", radar_id="rad_1"
            )
            assert latest_s2_with_radar is not None and latest_s2_with_radar.brief_id == "brf_p1"

            # Add a newer combined radar brief (source_id=None, radar_id="rad_1") -> wins for src_1!
            brf_radar_combined = RadarBriefRow(
                brief_id="brf_rad_comb",
                radar_id="rad_1",
                source_id=None,
                headline="Combined Radar brief",
                summary="Cross-source summary",
                source_ids=["src_1", "src_2"],
                status="fallback_host",
                created_at=_T3,
            )
            RadarBriefRepository.insert(conn, brf_radar_combined)
            latest_s1_with_radar = RadarBriefRepository.get_latest_for_source(
                conn, "src_1", radar_id="rad_1"
            )
            assert (
                latest_s1_with_radar is not None and latest_s1_with_radar.brief_id == "brf_rad_comb"
            )
            # Without radar_id, src_1 still returns its own source brief brf_p1.
            latest_s1_only = RadarBriefRepository.get_latest_for_source(conn, "src_1")
            assert latest_s1_only is not None and latest_s1_only.brief_id == "brf_p1"

            # 5. list_page keyset pagination, include_pending filter, radar/source filters, limits.
            brf_s3 = RadarBriefRow(
                brief_id="brf_s3",
                radar_id=None,
                source_id="src_3",
                headline="Standalone brief",
                summary="Standalone summary",
                status="ok",
                created_at=_T2,
            )
            brf_tie_1 = RadarBriefRow(
                brief_id="brf_tie_1",
                radar_id="rad_1",
                source_id="src_1",
                headline="Tie 1",
                summary="S",
                status="ok",
                created_at=_T2,
            )
            brf_tie_2 = RadarBriefRow(
                brief_id="brf_tie_2",
                radar_id="rad_1",
                source_id="src_1",
                headline="Tie 2",
                summary="S",
                status="ok",
                created_at=_T2,
            )
            RadarBriefRepository.insert(conn, brf_s3)
            RadarBriefRepository.insert(conn, brf_tie_1)
            RadarBriefRepository.insert(conn, brf_tie_2)

            # Walk ALL briefs 2 at a time (including pending brf_p2).
            walked_ids: list[str] = []
            cursor: str | None = None
            while True:
                page, cursor = RadarBriefRepository.list_page(conn, limit=2, cursor=cursor)
                walked_ids.extend(b.brief_id for b in page)
                if cursor is None:
                    break
            assert walked_ids == [
                "brf_rad_comb",  # _T3
                "brf_tie_2",  # _T2
                "brf_tie_1",  # _T2
                "brf_s3",  # _T2
                "brf_p2",  # _T1 (pending)
                "brf_p1",  # _T0
            ]

            # include_pending=False excludes brf_p2.
            finalized_only, _ = RadarBriefRepository.list_page(
                conn, radar_id="rad_1", include_pending=False, limit=10
            )
            assert [b.brief_id for b in finalized_only] == [
                "brf_rad_comb",
                "brf_tie_2",
                "brf_tie_1",
                "brf_p1",
            ]

            # Filter by source_id.
            src1_briefs, _ = RadarBriefRepository.list_page(conn, source_id="src_1", limit=10)
            assert [b.brief_id for b in src1_briefs] == ["brf_tie_2", "brf_tie_1", "brf_p1"]

            # Limit bounds 1..200 & bad cursor.
            for bad_limit in (0, -1, 201, True, False):
                with pytest.raises(ValueError):
                    RadarBriefRepository.list_page(conn, limit=bad_limit)
            with pytest.raises(InvalidCursorError):
                RadarBriefRepository.list_page(
                    conn, cursor=encode_alert_cursor(created_at=_T2, alert_id="al_1")
                )

            # 6. prune_older_than deletes finalized rows strictly older than cutoff,
            #    cascades linked alerts (ON DELETE CASCADE) while preserving feedback (SET NULL),
            #    NEVER deletes pending rows (even when older than cutoff!), and keeps cutoff == ts.
            AlertRepository.insert(
                conn,
                AlertRow(
                    alert_id="al_linked_old_brief",
                    brief_id="brf_p1",
                    radar_id="rad_1",
                    source_id="src_1",
                    severity="low",
                    title="Old brief alert",
                    body="Linked alert",
                    created_at=_T3,
                ),
            )
            FeedbackRepository.upsert(
                conn,
                FeedbackRow(
                    feedback_id="fb_linked_old_brief",
                    source_id="src_1",
                    record_key="K_OLD",
                    brief_id="brf_p1",
                    vote="up",
                    created_at=_T0,
                    updated_at=_T0,
                ),
            )
            cutoff = _T2
            pruned = RadarBriefRepository.prune_older_than(conn, cutoff=cutoff)
            # Only brf_p1 (_T0, ok) is pruned; brf_p2 (_T1, pending) & _T2 rows MUST survive.
            assert pruned == 1
            assert RadarBriefRepository.get(conn, "brf_p1") is None
            assert AlertRepository.get(conn, "al_linked_old_brief") is None
            surviving_fb = FeedbackRepository.get(conn, "fb_linked_old_brief")
            assert surviving_fb is not None and surviving_fb.brief_id is None
            assert RadarBriefRepository.get(conn, "brf_p2") is not None
            assert RadarBriefRepository.get(conn, "brf_s3") is not None
            assert RadarBriefRepository.get(conn, "brf_rad_comb") is not None
            assert RadarBriefRepository.get_latest_for_source(conn, "src_unknown") is None

            # Naive datetime cutoff is rejected.
            with pytest.raises(ValueError):
                RadarBriefRepository.prune_older_than(conn, cutoff=datetime(2026, 12, 11, 10, 0, 0))

        await db.run(_exercise)
    finally:
        await db.close()


async def test_alert_repository_crud_pagination_read_state_and_pruning(tmp_path: Path) -> None:
    """AlertRow validation, keyset pagination, unread counts, idempotent mark_read, prune."""
    # Validation guards on AlertRow.
    with pytest.raises(ValidationError):
        AlertRow(
            alert_id="al_bad",
            radar_id=None,
            source_id=None,
            severity="high",
            title="Title",
            body="Body",
            created_at=_T0,
        )
    for bad_fields in (
        {"title": "   ", "body": "Valid"},
        {"title": "Valid", "body": "   "},
        {"title": "Valid", "body": "Valid", "severity": "critical"},
        {"title": "Valid", "body": "Valid", "probation_badge": "   "},
    ):
        payload: dict[str, Any] = {
            "alert_id": "al_v",
            "source_id": "src_1",
            "severity": "medium",
            "created_at": _T0,
            **bad_fields,
        }
        with pytest.raises(ValidationError):
            AlertRow.model_validate(payload)

    # Cursor validation.
    ac = encode_alert_cursor(created_at=_T1, alert_id="al_1")
    assert decode_alert_cursor(ac) == (_T1, "al_1")
    with pytest.raises(InvalidCursorError):
        decode_alert_cursor(encode_radar_brief_cursor(created_at=_T1, brief_id="brf_1"))
    with pytest.raises(InvalidCursorError):
        decode_alert_cursor("not-valid-base64!")

    db = Database(tmp_path / "alerts.db")
    await db.initialize()
    try:

        def _exercise(conn: sqlite3.Connection) -> None:
            RadarRepository.insert(
                conn, RadarRow(radar_id="rad_1", name="R1", created_at=_T0, updated_at=_T0)
            )
            RadarRepository.insert(
                conn, RadarRow(radar_id="rad_2", name="R2", created_at=_T0, updated_at=_T0)
            )
            SourceRepository.insert(conn, _make_source("src_1", radar_id="rad_1"))
            SourceRepository.insert(conn, _make_source("src_2", radar_id="rad_2"))

            alerts = [
                AlertRow(
                    alert_id="al_1",
                    radar_id="rad_1",
                    source_id="src_1",
                    severity="low",
                    title="Old alert",
                    body="Body 1",
                    links=[{"label": "Grant 1", "url": "https://example.org/g/1"}],
                    probation_badge="Doğrulama 1/2",
                    created_at=_T0,
                ),
                AlertRow(
                    alert_id="al_2",
                    radar_id="rad_1",
                    source_id="src_1",
                    severity="medium",
                    title="Tie A",
                    body="Body 2",
                    created_at=_T1,
                ),
                AlertRow(
                    alert_id="al_3",
                    radar_id="rad_2",
                    source_id="src_2",
                    severity="high",
                    title="Tie B",
                    body="Body 3",
                    created_at=_T1,
                ),
                AlertRow(
                    alert_id="al_4",
                    radar_id="rad_1",
                    source_id=None,
                    severity="high",
                    title="Newest radar batch alert",
                    body="Body 4",
                    created_at=_T2,
                ),
            ]
            for a in alerts:
                AlertRepository.insert(conn, a)

            assert AlertRepository.get(conn, "al_1") == alerts[0]
            assert AlertRepository.get(conn, "al_missing") is None
            assert AlertRepository.count_unread(conn) == 4
            assert AlertRepository.count_unread(conn, radar_id="rad_1") == 3
            assert AlertRepository.count_unread(conn, radar_id="rad_2") == 1

            # Walk all alerts with limit=2 (created_at DESC, alert_id DESC).
            walked: list[str] = []
            cur: str | None = None
            while True:
                page, cur = AlertRepository.list_page(conn, limit=2, cursor=cur)
                walked.extend(a.alert_id for a in page)
                if cur is None:
                    break
            assert walked == ["al_4", "al_3", "al_2", "al_1"]

            # Limit validation 1..200 and malformed cursor.
            for bad_limit in (0, -5, 201, True):
                with pytest.raises(ValueError):
                    AlertRepository.list_page(conn, limit=bad_limit)
            with pytest.raises(InvalidCursorError):
                AlertRepository.list_page(
                    conn, cursor=encode_radar_brief_cursor(created_at=_T1, brief_id="b")
                )

            # mark_read is idempotent (preserves original read_at!) and returns None when missing.
            marked = AlertRepository.mark_read(conn, "al_2", read_at=_T3)
            assert marked is not None and marked.read_at == _T3
            marked_again = AlertRepository.mark_read(conn, "al_2", read_at=_T4)
            assert marked_again is not None and marked_again.read_at == _T3
            assert AlertRepository.mark_read(conn, "al_missing", read_at=_T3) is None

            assert AlertRepository.count_unread(conn) == 3
            assert AlertRepository.count_unread(conn, radar_id="rad_1") == 2

            # unread_only=True paginated walk + radar_id + source_id filters.
            unread_walked: list[str] = []
            unread_cur: str | None = None
            while True:
                u_page, unread_cur = AlertRepository.list_page(
                    conn, unread_only=True, limit=1, cursor=unread_cur
                )
                unread_walked.extend(a.alert_id for a in u_page)
                if unread_cur is None:
                    break
            assert unread_walked == ["al_4", "al_3", "al_1"]

            r1_unread, _ = AlertRepository.list_page(
                conn, radar_id="rad_1", unread_only=True, limit=10
            )
            assert [a.alert_id for a in r1_unread] == ["al_4", "al_1"]
            s1_all, _ = AlertRepository.list_page(conn, source_id="src_1", limit=10)
            assert [a.alert_id for a in s1_all] == ["al_2", "al_1"]

            # Naive datetimes rejected on mark_read / mark_all_read / prune_older_than.
            naive = datetime(2026, 12, 11, 10, 0, 0)
            with pytest.raises(ValueError):
                AlertRepository.mark_read(conn, "al_1", read_at=naive)
            with pytest.raises(ValueError):
                AlertRepository.mark_all_read(conn, read_at=naive)
            with pytest.raises(ValueError):
                AlertRepository.prune_older_than(conn, cutoff=naive)

            # mark_all_read scoped to radar_id only marks that radar's unread alerts.
            assert AlertRepository.mark_all_read(conn, read_at=_T3, radar_id="rad_1") == 2
            assert AlertRepository.mark_all_read(conn, read_at=_T4, radar_id="rad_1") == 0
            assert AlertRepository.count_unread(conn, radar_id="rad_1") == 0
            assert AlertRepository.count_unread(conn, radar_id="rad_2") == 1
            assert AlertRepository.count_unread(conn) == 1

            # mark_all_read globally marks remaining unread alert(s).
            assert AlertRepository.mark_all_read(conn, read_at=_T4) == 1
            assert AlertRepository.count_unread(conn) == 0

            # prune_older_than deletes strictly older alerts (keeps == cutoff).
            tz_plus3 = timezone(timedelta(hours=3))
            cutoff_plus3 = _T1.astimezone(tz_plus3)  # equals _T1 in UTC
            assert AlertRepository.prune_older_than(conn, cutoff=cutoff_plus3) == 1
            assert AlertRepository.get(conn, "al_1") is None
            assert AlertRepository.get(conn, "al_2") is not None
            assert AlertRepository.get(conn, "al_3") is not None
            assert AlertRepository.get(conn, "al_4") is not None

        await db.run(_exercise)
    finally:
        await db.close()


async def test_feedback_repository_validation_upsert_preservation_and_delete(
    tmp_path: Path,
) -> None:
    """FeedbackRow single-line note <= 280, upsert preserves feedback_id/created_at, D5 delete."""
    # Note validation: <= 280 single-line, trims whitespace, blank normalizes to None.
    fb_trimmed = FeedbackRow(
        feedback_id="fb_v1",
        source_id="src_1",
        record_key="K1",
        vote="up",
        note="  Çok ilgili burs  ",
        created_at=_T0,
        updated_at=_T0,
    )
    assert fb_trimmed.note == "Çok ilgili burs"

    fb_blank_note = FeedbackRow(
        feedback_id="fb_v2",
        source_id="src_1",
        record_key="K2",
        vote="down",
        note="   ",
        created_at=_T0,
        updated_at=_T0,
    )
    assert fb_blank_note.note is None

    assert (
        FeedbackRow(
            feedback_id="fb_v3",
            source_id="src_1",
            record_key="K3",
            vote="up",
            note="n" * 280,
            created_at=_T0,
            updated_at=_T0,
        ).note
        == "n" * 280
    )

    for bad_note in (
        "n" * 281,
        "line1\nline2",
        "line1\rline2",
        "tab\there",
        "zero\x00byte",
        "del\x7fchar",
        "uni\u2028sep",
        "uni\u2029sep",
    ):
        with pytest.raises(ValidationError):
            FeedbackRow(
                feedback_id="fb_bad",
                source_id="src_1",
                record_key="K1",
                vote="up",
                note=bad_note,
                created_at=_T0,
                updated_at=_T0,
            )

    with pytest.raises(ValidationError):
        FeedbackRow(
            feedback_id="fb_ts",
            source_id="src_1",
            record_key="K1",
            vote="up",
            created_at=_T1,
            updated_at=_T0,
        )

    db = Database(tmp_path / "feedback.db")
    await db.initialize()
    try:

        def _exercise(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(conn, _make_source("src_1"))
            SourceRepository.insert(conn, _make_source("src_2"))
            RunRepository.insert(conn, _make_run("run_1", "src_1", started_at=_T0))
            ChangeEventRepository.insert(
                conn,
                ChangeEvent(
                    event_id="evt_1",
                    source_id="src_1",
                    run_id="run_1",
                    record_key="K1",
                    kind="new",
                    after={"id": "K1"},
                    created_at=_T0,
                ),
            )
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="brf_1",
                    source_id="src_1",
                    headline="Brief 1",
                    summary="Summary",
                    status="ok",
                    created_at=_T0,
                ),
            )
            RadarBriefRepository.insert(
                conn,
                RadarBriefRow(
                    brief_id="brf_2",
                    source_id="src_1",
                    headline="Brief 2",
                    summary="Summary 2",
                    status="ok",
                    created_at=_T1,
                ),
            )

            # Initial insert via upsert.
            initial = FeedbackRow(
                feedback_id="fb_orig",
                source_id="src_1",
                record_key="K1",
                event_id="evt_1",
                brief_id="brf_1",
                vote="up",
                note="First note",
                created_at=_T0,
                updated_at=_T0,
            )
            persisted_1 = FeedbackRepository.upsert(conn, initial)
            assert persisted_1 == initial
            assert FeedbackRepository.get(conn, "fb_orig") == initial
            assert FeedbackRepository.get_by_source_and_key(conn, "src_1", "K1") == initial

            # Conflicting upsert on (src_1, K1) MUST preserve original feedback_id & created_at,
            # COALESCE event_id/brief_id when incoming is None, and update vote/note/updated_at!
            conflict_update = FeedbackRow(
                feedback_id="fb_should_not_replace_id",
                source_id="src_1",
                record_key="K1",
                event_id=None,
                brief_id="brf_2",
                vote="down",
                note="Updated note",
                created_at=_T2,
                updated_at=_T2,
            )
            persisted_2 = FeedbackRepository.upsert(conn, conflict_update)
            assert persisted_2.feedback_id == "fb_orig"
            assert persisted_2.created_at == _T0
            assert persisted_2.updated_at == _T2
            assert persisted_2.vote == "down"
            assert persisted_2.note == "Updated note"
            assert persisted_2.event_id == "evt_1"  # preserved via COALESCE!
            assert persisted_2.brief_id == "brf_2"  # overwritten because non-None!
            assert FeedbackRepository.get(conn, "fb_should_not_replace_id") is None

            # Upserting with note=None explicitly clears note.
            cleared = FeedbackRepository.upsert(
                conn,
                FeedbackRow(
                    feedback_id="fb_ignored_3",
                    source_id="src_1",
                    record_key="K1",
                    event_id=None,
                    brief_id=None,
                    vote="up",
                    note=None,
                    created_at=_T3,
                    updated_at=_T3,
                ),
            )
            assert cleared.feedback_id == "fb_orig"
            assert cleared.note is None
            assert cleared.brief_id == "brf_2"

            # Additional rows across src_1 and src_2 for list / delete checks.
            fb_s1_k2 = FeedbackRepository.upsert(
                conn,
                FeedbackRow(
                    feedback_id="fb_s1_k2",
                    source_id="src_1",
                    record_key="K2",
                    vote="down",
                    created_at=_T1,
                    updated_at=_T1,
                ),
            )
            fb_s2_k1 = FeedbackRepository.upsert(
                conn,
                FeedbackRow(
                    feedback_id="fb_s2_k1",
                    source_id="src_2",
                    record_key="K1",
                    vote="up",
                    created_at=_T4,
                    updated_at=_T4,
                ),
            )

            assert [f.feedback_id for f in FeedbackRepository.list_for_source(conn, "src_1")] == [
                "fb_orig",  # updated _T3
                "fb_s1_k2",  # updated _T1
            ]
            assert [f.feedback_id for f in FeedbackRepository.list_all(conn)] == [
                "fb_s2_k1",  # _T4
                "fb_orig",  # _T3
                "fb_s1_k2",  # _T1
            ]
            assert [f.feedback_id for f in FeedbackRepository.list_all(conn, limit=2)] == [
                "fb_s2_k1",
                "fb_orig",
            ]

            # delete_by_id.
            assert FeedbackRepository.delete_by_id(conn, fb_s1_k2.feedback_id) is True
            assert FeedbackRepository.delete_by_id(conn, fb_s1_k2.feedback_id) is False

            # delete_for_source (D5) only deletes src_1 rows, leaving src_2 untouched.
            assert FeedbackRepository.delete_for_source(conn, "src_1") == 1
            assert FeedbackRepository.delete_for_source(conn, "src_1") == 0
            assert FeedbackRepository.list_for_source(conn, "src_1") == []
            assert FeedbackRepository.get(conn, fb_s2_k1.feedback_id) == fb_s2_k1

        await db.run(_exercise)
    finally:
        await db.close()


async def test_probation_verification_inconclusive_day_cap_and_unchanged_skipped(
    tmp_path: Path,
) -> None:
    """C8 count_inconclusive_for_day strict UTC day bounds + m9 is_latest_unchanged_skipped."""
    db = Database(tmp_path / "probation_m3.db")
    await db.initialize()
    try:

        def _exercise(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(conn, _make_source("src_1"))
            SourceRepository.insert(conn, _make_source("src_2"))

            # Day boundaries around 2026-12-31 (also tests year rollover to 2027-01-01!).
            prev_day_end = datetime(2026, 12, 30, 23, 59, 59, 999999, tzinfo=UTC)
            day_start = datetime(2026, 12, 31, 0, 0, 0, 0, tzinfo=UTC)
            day_mid = datetime(2026, 12, 31, 12, 30, 0, 0, tzinfo=UTC)
            day_end = datetime(2026, 12, 31, 23, 59, 59, 999999, tzinfo=UTC)
            next_day_start = datetime(2027, 1, 1, 0, 0, 0, 0, tzinfo=UTC)

            rows = [
                # Outside before day_start -> NOT counted for 2026-12-31.
                ProbationVerificationRow(
                    verification_id="pv_prev",
                    source_id="src_1",
                    spec_version=1,
                    record_set_fingerprint="fp_a",
                    outcome="inconclusive",
                    created_at=prev_day_end,
                ),
                # 3 qualifying inconclusive rows on 2026-12-31 (start through 23:59:59.999999).
                ProbationVerificationRow(
                    verification_id="pv_d1",
                    source_id="src_1",
                    spec_version=1,
                    record_set_fingerprint="fp_a",
                    outcome="inconclusive",
                    created_at=day_start,
                ),
                ProbationVerificationRow(
                    verification_id="pv_d2",
                    source_id="src_1",
                    spec_version=1,
                    record_set_fingerprint="fp_a",
                    outcome="inconclusive",
                    created_at=day_mid,
                ),
                ProbationVerificationRow(
                    verification_id="pv_d3",
                    source_id="src_1",
                    spec_version=1,
                    record_set_fingerprint="fp_a",
                    outcome="inconclusive",
                    created_at=day_end,
                ),
                # Next day 00:00:00Z -> excluded from 2026-12-31, counted on 2027-01-01!
                ProbationVerificationRow(
                    verification_id="pv_next",
                    source_id="src_1",
                    spec_version=1,
                    record_set_fingerprint="fp_a",
                    outcome="inconclusive",
                    created_at=next_day_start,
                ),
                # Different outcome, fingerprint, spec_version, source -> NOT counted.
                ProbationVerificationRow(
                    verification_id="pv_other_outcome",
                    source_id="src_1",
                    spec_version=1,
                    record_set_fingerprint="fp_a",
                    outcome="failed",
                    created_at=day_mid,
                ),
                ProbationVerificationRow(
                    verification_id="pv_other_fp",
                    source_id="src_1",
                    spec_version=1,
                    record_set_fingerprint="fp_b",
                    outcome="inconclusive",
                    created_at=day_mid,
                ),
                ProbationVerificationRow(
                    verification_id="pv_other_ver",
                    source_id="src_1",
                    spec_version=2,
                    record_set_fingerprint="fp_a",
                    outcome="inconclusive",
                    created_at=day_mid,
                ),
                ProbationVerificationRow(
                    verification_id="pv_other_src",
                    source_id="src_2",
                    spec_version=1,
                    record_set_fingerprint="fp_a",
                    outcome="inconclusive",
                    created_at=day_mid,
                ),
            ]
            for r in rows:
                ProbationVerificationRepository.insert(conn, r)

            assert (
                ProbationVerificationRepository.count_inconclusive_for_day(
                    conn,
                    source_id="src_1",
                    spec_version=1,
                    record_set_fingerprint="fp_a",
                    day_utc="2026-12-31",
                )
                == 3
            )
            assert (
                ProbationVerificationRepository.count_inconclusive_for_day(
                    conn,
                    source_id="src_1",
                    spec_version=1,
                    record_set_fingerprint="fp_a",
                    day_utc="2027-01-01",
                )
                == 1
            )
            assert (
                ProbationVerificationRepository.count_inconclusive_for_day(
                    conn,
                    source_id="src_1",
                    spec_version=1,
                    record_set_fingerprint="fp_a",
                    day_utc="2026-12-30",
                )
                == 1
            )

            # Confirm index-friendly lookup plan on probation_verifications.
            plan_rows = conn.execute(
                """
                EXPLAIN QUERY PLAN
                SELECT COUNT(*) AS cnt
                FROM probation_verifications
                WHERE source_id = ?
                  AND spec_version = ?
                  AND record_set_fingerprint = ?
                  AND outcome = 'inconclusive'
                  AND created_at >= ?
                  AND created_at < ?
                """,
                (
                    "src_1",
                    1,
                    "fp_a",
                    "2026-12-31T00:00:00.000000Z",
                    "2027-01-01T00:00:00.000000Z",
                ),
            ).fetchall()
            plan_text = " ".join(str(row["detail"]) for row in plan_rows)
            assert "SEARCH probation_verifications USING INDEX" in plan_text
            assert (
                "idx_probation_verifications_source_created" in plan_text
                or "idx_probation_verifications_lookup" in plan_text
            )

            # Malformed day_utc strings strictly rejected.
            for bad_day in (
                "",
                "2026-12-1",
                "2026-13-01",
                "2026-02-29",  # non-leap year
                "2026-12-31T00:00:00Z",
                "2026/12/31",
                "not-a-date",
            ):
                with pytest.raises(ValueError):
                    ProbationVerificationRepository.count_inconclusive_for_day(
                        conn,
                        source_id="src_1",
                        spec_version=1,
                        record_set_fingerprint="fp_a",
                        day_utc=bad_day,
                    )

            # m9: is_latest_unchanged_skipped checks ONLY latest row for (source_id, spec_version).
            assert (
                ProbationVerificationRepository.is_latest_unchanged_skipped(
                    conn,
                    source_id="src_2",
                    spec_version=2,
                    record_set_fingerprint="fp_x",
                )
                is False
            )

            # Latest for (src_1, v1) is currently pv_next (outcome='inconclusive') -> False.
            assert (
                ProbationVerificationRepository.is_latest_unchanged_skipped(
                    conn,
                    source_id="src_1",
                    spec_version=1,
                    record_set_fingerprint="fp_a",
                )
                is False
            )

            # Insert an unchanged_skipped row newer than pv_next for (src_1, v1) with fp_a.
            t_skip = next_day_start + timedelta(minutes=5)
            ProbationVerificationRepository.insert(
                conn,
                ProbationVerificationRow(
                    verification_id="pv_skip_1",
                    source_id="src_1",
                    spec_version=1,
                    record_set_fingerprint="fp_a",
                    outcome="unchanged_skipped",
                    created_at=t_skip,
                ),
            )
            assert (
                ProbationVerificationRepository.is_latest_unchanged_skipped(
                    conn,
                    source_id="src_1",
                    spec_version=1,
                    record_set_fingerprint="fp_a",
                )
                is True
            )
            # Different fingerprint or spec_version -> False!
            assert (
                ProbationVerificationRepository.is_latest_unchanged_skipped(
                    conn,
                    source_id="src_1",
                    spec_version=1,
                    record_set_fingerprint="fp_other",
                )
                is False
            )
            assert (
                ProbationVerificationRepository.is_latest_unchanged_skipped(
                    conn,
                    source_id="src_1",
                    spec_version=2,
                    record_set_fingerprint="fp_a",
                )
                is False
            )

            # A newer verified row supersedes unchanged_skipped -> back to False!
            ProbationVerificationRepository.insert(
                conn,
                ProbationVerificationRow(
                    verification_id="pv_verified_after",
                    source_id="src_1",
                    spec_version=1,
                    record_set_fingerprint="fp_a",
                    outcome="verified",
                    created_at=t_skip + timedelta(minutes=1),
                ),
            )
            assert (
                ProbationVerificationRepository.is_latest_unchanged_skipped(
                    conn,
                    source_id="src_1",
                    spec_version=1,
                    record_set_fingerprint="fp_a",
                )
                is False
            )

            # Tie-breaker on identical created_at: higher verification_id wins!
            ProbationVerificationRepository.insert(
                conn,
                ProbationVerificationRow(
                    verification_id="pv_z_skip_tie",
                    source_id="src_1",
                    spec_version=1,
                    record_set_fingerprint="fp_a",
                    outcome="unchanged_skipped",
                    created_at=t_skip + timedelta(minutes=1),
                ),
            )
            assert (
                ProbationVerificationRepository.is_latest_unchanged_skipped(
                    conn,
                    source_id="src_1",
                    spec_version=1,
                    record_set_fingerprint="fp_a",
                )
                is True
            )

        await db.run(_exercise)
    finally:
        await db.close()
