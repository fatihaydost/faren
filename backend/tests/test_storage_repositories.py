"""Tests for SQLite migration 0002_core_tables.sql, RunRow lifecycle, and repositories."""

from __future__ import annotations

import ast
import base64
import json
import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from faren.radar.models import ChangeEvent, HealthMetrics, RunResult
from faren.records.models import FieldDef, Record, RecordSchema
from faren.sources.models import (
    BuiltinExtractorRef,
    FetchPlan,
    SnapshotBundle,
    SnapshotDoc,
    SourceSpec,
)
from faren.storage.db import Database, open_connection, run_migrations
from faren.storage.repositories import (
    ChangeEventRepository,
    InvalidCursorError,
    RecordRepository,
    RunRepository,
    RunRow,
    SnapshotRepository,
    SnapshotRow,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
    decode_change_event_cursor,
    decode_record_cursor,
    encode_change_event_cursor,
    encode_record_cursor,
)
from faren.time import format_sqlite_utc

_SHA256_A = "a" * 64
_BASE_TS = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)


def _make_source(
    source_id: str = "src_alpha",
    *,
    name: str = "Alpha Scholarships",
    seed_url: str = "https://example.org/announcements",
    health_state: str = "healthy",
    created_at: datetime = _BASE_TS,
    updated_at: datetime | None = None,
) -> SourceRow:
    return SourceRow.model_validate(
        {
            "source_id": source_id,
            "name": name,
            "seed_url": seed_url,
            "active_spec_version": 1,
            "graduation_state": "exploring",
            "health_state": health_state,
            "baseline_established": False,
            "consecutive_suspect_runs": 0,
            "last_healthy_bundle_id": None,
            "last_run_at": None,
            "last_healthy_at": None,
            "created_at": created_at,
            "updated_at": updated_at if updated_at is not None else created_at,
        }
    )


def _make_spec(version: int = 1) -> SourceSpec:
    return SourceSpec(
        version=version,
        fetch_plan=FetchPlan(seed_urls=["https://example.org/announcements"]),
        record_schema=RecordSchema(
            fields=[
                FieldDef(name="id", type="str", required=True),
                FieldDef(name="title", type="str", required=True),
            ]
        ),
        record_key=["id"],
        extractor=BuiltinExtractorRef(builtin_id="fixture_announcements_v1"),
    )


def _make_bundle(
    bundle_id: str,
    source_id: str = "src_alpha",
    *,
    fetched_at: datetime = _BASE_TS,
) -> SnapshotBundle:
    return SnapshotBundle(
        bundle_id=bundle_id,
        source_id=source_id,
        fetched_at=fetched_at,
        documents=[
            SnapshotDoc(
                url="https://example.org/announcements",
                content_type="text/html; charset=utf-8",
                status_code=200,
                sha256=_SHA256_A,
                raw_bytes_path="doc_000.bin",
            )
        ],
    )


def _make_run(
    run_id: str,
    source_id: str = "src_alpha",
    *,
    status: str = "running",
    started_at: datetime = _BASE_TS,
    finished_at: datetime | None = None,
    duration_ms: float | None = None,
    records_extracted: int = 0,
    changes_detected: int = 0,
    health_metrics: HealthMetrics | None = None,
    error_message: str | None = None,
) -> RunRow:
    return RunRow.model_validate(
        {
            "run_id": run_id,
            "source_id": source_id,
            "spec_version": 1,
            "status": status,
            "started_at": started_at,
            "finished_at": finished_at,
            "duration_ms": duration_ms,
            "records_extracted": records_extracted,
            "changes_detected": changes_detected,
            "llm_calls": 0,
            "total_tokens": 0,
            "health_metrics": health_metrics,
            "error_message": error_message,
        }
    )


def test_migration_0002_is_idempotent_and_enforces_uniques_and_fks(tmp_path: Path) -> None:
    db_path = tmp_path / "core_tables.db"
    conn = open_connection(db_path)
    try:
        applied_first = run_migrations(conn)
        assert "0001_initial.sql" in applied_first
        assert "0002_core_tables.sql" in applied_first
        assert run_migrations(conn) == []

        tables = {
            str(row["name"])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert {
            "sources",
            "source_specs",
            "snapshots",
            "records",
            "change_events",
            "runs",
        }.issubset(tables)

        indexes = {
            str(row["name"])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert {
            "idx_snapshots_source_fetched",
            "idx_records_source_status",
            "idx_change_events_source_created",
            "idx_runs_source_started",
        }.issubset(indexes)

        # is_stale MUST NOT be a column on sources (derived from health_state != 'healthy').
        source_columns = {
            str(row["name"]) for row in conn.execute("PRAGMA table_info(sources)").fetchall()
        }
        assert "is_stale" not in source_columns

        # Seed valid parent source + run.
        SourceRepository.insert(conn, _make_source("src_1"))
        SourceSpecRepository.insert(conn, "src_1", _make_spec(version=1), created_at=_BASE_TS)
        RunRepository.insert(conn, _make_run("run_1", "src_1"))
        RecordRepository.insert(
            conn,
            "src_1",
            Record(
                record_key="KEY-1",
                data={"id": "KEY-1", "title": "First"},
                status="active",
                first_seen=_BASE_TS,
                last_seen=_BASE_TS,
            ),
        )
        conn.commit()

        # Duplicate (source_id, version) in source_specs raises IntegrityError.
        with pytest.raises(sqlite3.IntegrityError):
            SourceSpecRepository.insert(conn, "src_1", _make_spec(version=1), created_at=_BASE_TS)
        conn.rollback()

        # Duplicate (source_id, record_key) in records raises IntegrityError on direct insert.
        with pytest.raises(sqlite3.IntegrityError):
            RecordRepository.insert(
                conn,
                "src_1",
                Record(
                    record_key="KEY-1",
                    data={"id": "KEY-1", "title": "Duplicate"},
                    status="active",
                    first_seen=_BASE_TS,
                    last_seen=_BASE_TS,
                ),
            )
        conn.rollback()

        # Unknown source_id in records / runs / snapshots / source_specs raises IntegrityError.
        with pytest.raises(sqlite3.IntegrityError):
            RecordRepository.insert(
                conn,
                "src_missing",
                Record(
                    record_key="KEY-X",
                    data={"id": "KEY-X"},
                    status="active",
                    first_seen=_BASE_TS,
                    last_seen=_BASE_TS,
                ),
            )
        conn.rollback()

        with pytest.raises(sqlite3.IntegrityError):
            RunRepository.insert(conn, _make_run("run_orphan", "src_missing"))
        conn.rollback()

        with pytest.raises(sqlite3.IntegrityError):
            SnapshotRepository.insert(conn, _make_bundle("bnd_orphan", "src_missing"))
        conn.rollback()

        with pytest.raises(sqlite3.IntegrityError):
            SourceSpecRepository.insert(
                conn, "src_missing", _make_spec(version=1), created_at=_BASE_TS
            )
        conn.rollback()

        # Unknown run_id in change_events raises IntegrityError.
        with pytest.raises(sqlite3.IntegrityError):
            ChangeEventRepository.insert(
                conn,
                ChangeEvent(
                    event_id="evt_bad_run",
                    source_id="src_1",
                    run_id="run_missing",
                    record_key="KEY-1",
                    kind="new",
                    after={"id": "KEY-1"},
                    created_at=_BASE_TS,
                ),
            )
        conn.rollback()

        # CHECK constraints reject invalid enum values across tables.
        ts_str = format_sqlite_utc(_BASE_TS)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO sources (
                    source_id, name, seed_url, active_spec_version, graduation_state, health_state,
                    baseline_established, consecutive_suspect_runs, created_at, updated_at
                ) VALUES (
                    'src_bad_grad', 'Bad', 'https://example.org/a', 1,
                    'invalid_grad', 'healthy', 0, 0, ?, ?
                )
                """,
                (ts_str, ts_str),
            )
        conn.rollback()

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO sources (
                    source_id, name, seed_url, active_spec_version, graduation_state, health_state,
                    baseline_established, consecutive_suspect_runs, created_at, updated_at
                ) VALUES (
                    'src_bad_health', 'Bad', 'https://example.org/a', 1,
                    'exploring', 'broken_state', 0, 0, ?, ?
                )
                """,
                (ts_str, ts_str),
            )
        conn.rollback()

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO records (
                    source_id, record_key, data_json, status, first_seen, last_seen
                )
                VALUES ('src_1', 'KEY-BAD', '{}', 'deleted', ?, ?)
                """,
                (ts_str, ts_str),
            )
        conn.rollback()

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO runs (run_id, source_id, spec_version, status, started_at)
                VALUES ('run_bad_status', 'src_1', 1, 'crashed', ?)
                """,
                (ts_str,),
            )
        conn.rollback()

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO change_events (
                    event_id, source_id, run_id, record_key, kind,
                    changed_fields_json, quarantined, created_at
                ) VALUES ('evt_bad_kind', 'src_1', 'run_1', 'KEY-1', 'unknown_kind', '[]', 0, ?)
                """,
                (ts_str,),
            )
        conn.rollback()
    finally:
        conn.close()


async def test_repositories_cursor_pagination_utc_order_and_gone_reactivation(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "repos.db")
    await db.initialize()
    try:
        t0 = _BASE_TS
        t1 = t0 + timedelta(minutes=1)
        t2 = t0 + timedelta(minutes=2)
        t3 = t0 + timedelta(minutes=3)

        def seed_data(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(conn, _make_source("src_a", created_at=t0))
            SourceRepository.insert(conn, _make_source("src_b", name="Beta", created_at=t0))
            SourceSpecRepository.insert(conn, "src_a", _make_spec(version=1), created_at=t0)
            RunRepository.insert(
                conn,
                _make_run(
                    "run_1",
                    "src_a",
                    status="ok",
                    started_at=t0,
                    finished_at=t1,
                    duration_ms=60_000.0,
                    records_extracted=5,
                ),
            )
            RunRepository.insert(
                conn,
                _make_run(
                    "run_b1",
                    "src_b",
                    status="ok",
                    started_at=t0,
                    finished_at=t1,
                    duration_ms=1000.0,
                    records_extracted=1,
                ),
            )

            # 5 records for src_a including a composite \x1f key and Unicode characters.
            records_a = [
                Record(
                    record_key="SCH-01",
                    data={"id": "SCH-01", "title": "One"},
                    status="active",
                    first_seen=t0,
                    last_seen=t0,
                ),
                Record(
                    record_key="SCH-02\x1fİstanbul",
                    data={"id": "SCH-02", "title": "Two"},
                    status="active",
                    first_seen=t0,
                    last_seen=t0,
                ),
                Record(
                    record_key="SCH-03",
                    data={"id": "SCH-03", "title": "Three"},
                    status="gone",
                    first_seen=t0,
                    last_seen=t0,
                ),
                Record(
                    record_key="SCH-04",
                    data={"id": "SCH-04", "title": "Four"},
                    status="active",
                    first_seen=t0,
                    last_seen=t0,
                ),
                Record(
                    record_key="SCH-05",
                    data={"id": "SCH-05", "title": "Five"},
                    status="active",
                    first_seen=t0,
                    last_seen=t0,
                ),
            ]
            assert RecordRepository.upsert_many(conn, "src_a", records_a) == 5
            # Unrelated source record must never leak into src_a pagination or counts.
            RecordRepository.insert(
                conn,
                "src_b",
                Record(
                    record_key="OTHER-01",
                    data={"id": "OTHER-01"},
                    status="active",
                    first_seen=t0,
                    last_seen=t0,
                ),
            )

            # Change events with mixed offsets, microsecond variation, and an exact-timestamp tie.
            tz_plus3 = timezone(timedelta(hours=3))
            tz_minus5 = timezone(timedelta(hours=-5))
            events_a = [
                ChangeEvent(
                    event_id="01ARZ3NDEKTSV4RRFFQ69G5FA1",
                    source_id="src_a",
                    run_id="run_1",
                    record_key="SCH-01",
                    kind="new",
                    after={"id": "SCH-01"},
                    # Equivalent to 12:00:01.000000Z in UTC.
                    created_at=datetime(2026, 6, 1, 15, 0, 1, 0, tzinfo=tz_plus3),
                ),
                ChangeEvent(
                    event_id="01ARZ3NDEKTSV4RRFFQ69G5FA2",
                    source_id="src_a",
                    run_id="run_1",
                    record_key="SCH-02\x1fİstanbul",
                    kind="changed",
                    changed_fields=["title"],
                    before={"title": "Old"},
                    after={"title": "Two"},
                    # Equivalent to 12:00:01.500000Z in UTC.
                    created_at=datetime(2026, 6, 1, 7, 0, 1, 500000, tzinfo=tz_minus5),
                ),
                # Tie on exact timestamp 12:00:02.000000Z — event_id DESC breaks the tie.
                ChangeEvent(
                    event_id="01ARZ3NDEKTSV4RRFFQ69G5FA3",
                    source_id="src_a",
                    run_id="run_1",
                    record_key="SCH-03",
                    kind="gone",
                    before={"id": "SCH-03"},
                    created_at=datetime(2026, 6, 1, 12, 0, 2, 0, tzinfo=UTC),
                ),
                ChangeEvent(
                    event_id="01ARZ3NDEKTSV4RRFFQ69G5FA4",
                    source_id="src_a",
                    run_id="run_1",
                    record_key=None,
                    kind="bulk_summary",
                    after={"count": 6},
                    created_at=datetime(2026, 6, 1, 12, 0, 2, 0, tzinfo=UTC),
                ),
                ChangeEvent(
                    event_id="01ARZ3NDEKTSV4RRFFQ69G5FA5",
                    source_id="src_a",
                    run_id="run_1",
                    record_key=None,
                    kind="incident",
                    after={"reason": "key_drift"},
                    quarantined=True,
                    created_at=datetime(2026, 6, 1, 12, 0, 3, 250000, tzinfo=UTC),
                ),
            ]
            assert ChangeEventRepository.insert_many(conn, events_a) == 5
            ChangeEventRepository.insert(
                conn,
                ChangeEvent(
                    event_id="01ARZ3NDEKTSV4RRFFQ69G5FB1",
                    source_id="src_b",
                    run_id="run_b1",
                    record_key="OTHER-01",
                    kind="new",
                    after={"id": "OTHER-01"},
                    created_at=datetime(2026, 6, 1, 12, 0, 4, 0, tzinfo=UTC),
                ),
            )

        await db.run(seed_data)

        # 1) Records cursor pagination (limit=2 over 5 records) walks all 5 with zero overlap/gaps.
        def walk_records(conn: sqlite3.Connection) -> tuple[list[str], int, list[str], int]:
            all_keys: list[str] = []
            cursor: str | None = None
            pages = 0
            while True:
                page = RecordRepository.list_paginated(
                    conn, "src_a", status="all", limit=2, cursor=cursor
                )
                assert page.total_count == 5
                all_keys.extend(r.record_key for r in page.items)
                pages += 1
                if page.next_cursor is None:
                    break
                cursor = page.next_cursor

            # Exact multiple (4 active records, limit=2) ends on page 2 with next_cursor=None.
            p1 = RecordRepository.list_paginated(conn, "src_a", status="active", limit=2)
            assert p1.total_count == 4
            assert len(p1.items) == 2
            assert p1.next_cursor is not None

            p2 = RecordRepository.list_paginated(
                conn, "src_a", status="active", limit=2, cursor=p1.next_cursor
            )
            assert p2.total_count == 4
            assert len(p2.items) == 2
            assert p2.next_cursor is None

            active_keys = [r.record_key for r in p1.items] + [r.record_key for r in p2.items]
            active_count = SourceRepository.get_active_record_count(conn, "src_a")
            return all_keys, pages, active_keys, active_count

        all_keys, pages, active_keys, active_count = await db.run(walk_records)
        assert pages == 3
        assert all_keys == ["SCH-01", "SCH-02\x1fİstanbul", "SCH-04", "SCH-05", "SCH-03"]
        assert active_keys == ["SCH-01", "SCH-02\x1fİstanbul", "SCH-04", "SCH-05"]
        assert active_count == 4

        # 2) Change events cursor pagination walks newest-first by (created_at DESC, event_id DESC).
        def walk_events(conn: sqlite3.Connection) -> tuple[list[str], int]:
            seen_ids: list[str] = []
            cursor: str | None = None
            page_count = 0
            while True:
                page = ChangeEventRepository.list_paginated(conn, "src_a", limit=2, cursor=cursor)
                assert page.total_count == 5
                seen_ids.extend(evt.event_id for evt in page.items)
                page_count += 1
                if page.next_cursor is None:
                    break
                cursor = page.next_cursor
            return seen_ids, page_count

        event_ids, event_pages = await db.run(walk_events)
        assert event_pages == 3
        assert event_ids == [
            "01ARZ3NDEKTSV4RRFFQ69G5FA5",  # 12:00:03.250000Z
            "01ARZ3NDEKTSV4RRFFQ69G5FA4",  # 12:00:02.000000Z (FA4 > FA3)
            "01ARZ3NDEKTSV4RRFFQ69G5FA3",  # 12:00:02.000000Z
            "01ARZ3NDEKTSV4RRFFQ69G5FA2",  # 12:00:01.500000Z (from -05:00)
            "01ARZ3NDEKTSV4RRFFQ69G5FA1",  # 12:00:01.000000Z (from +03:00)
        ]

        # 3) Upserting a previously 'gone' record back to 'active' preserves original first_seen
        #    even if the incoming Record carries a newer first_seen timestamp (Review Focus #1).
        def reactivate_gone(conn: sqlite3.Connection) -> Record | None:
            reactivated = Record(
                record_key="SCH-03",
                data={"id": "SCH-03", "title": "Three Returned"},
                status="active",
                first_seen=t3,
                last_seen=t3,
            )
            RecordRepository.upsert_many(conn, "src_a", [reactivated])
            return RecordRepository.get(conn, "src_a", "SCH-03")

        persisted = await db.run(reactivate_gone)
        assert persisted is not None
        assert persisted.status == "active"
        assert persisted.first_seen == t0
        assert persisted.last_seen == t3
        assert persisted.data == {"id": "SCH-03", "title": "Three Returned"}
        assert await db.run(lambda c: SourceRepository.get_active_record_count(c, "src_a")) == 5

        # 4) Raising inside db.run(...) rolls back all partial writes atomically.
        def failing_multi_table_tx(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(conn, _make_source("src_rollback", created_at=t2))
            SourceSpecRepository.insert(conn, "src_rollback", _make_spec(version=1), created_at=t2)
            SnapshotRepository.insert(conn, _make_bundle("bnd_rb", "src_rollback", fetched_at=t2))
            RunRepository.insert(conn, _make_run("run_rb", "src_rollback", started_at=t2))
            RecordRepository.upsert_many(
                conn,
                "src_rollback",
                [
                    Record(
                        record_key="RB-1",
                        data={"id": "RB-1"},
                        status="active",
                        first_seen=t2,
                        last_seen=t2,
                    )
                ],
            )
            ChangeEventRepository.insert(
                conn,
                ChangeEvent(
                    event_id="evt_rb",
                    source_id="src_rollback",
                    run_id="run_rb",
                    record_key="RB-1",
                    kind="new",
                    after={"id": "RB-1"},
                    created_at=t2,
                ),
            )
            raise RuntimeError("simulated mid-transaction crash")

        with pytest.raises(RuntimeError, match="simulated mid-transaction crash"):
            await db.run(failing_multi_table_tx)

        def verify_rolled_back(conn: sqlite3.Connection) -> None:
            assert SourceRepository.get(conn, "src_rollback") is None
            assert SourceSpecRepository.get(conn, "src_rollback", 1) is None
            assert SnapshotRepository.get(conn, "bnd_rb") is None
            assert RunRepository.get(conn, "run_rb") is None
            assert RecordRepository.get(conn, "src_rollback", "RB-1") is None
            assert ChangeEventRepository.get(conn, "evt_rb") is None

        await db.run(verify_rolled_back)
    finally:
        await db.close()


async def test_run_repository_sweep_stale_running_marks_interrupted(tmp_path: Path) -> None:
    db = Database(tmp_path / "sweep.db")
    await db.initialize()
    try:
        t0 = _BASE_TS
        t1 = t0 + timedelta(seconds=10)
        t2 = t0 + timedelta(seconds=20)
        sweep_at = t0 + timedelta(seconds=45)

        def seed_runs(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(conn, _make_source("src_1", created_at=t0))
            # Completed 'ok' run must remain untouched.
            RunRepository.insert(
                conn,
                _make_run(
                    "run_ok",
                    "src_1",
                    status="ok",
                    started_at=t0,
                    finished_at=t1,
                    duration_ms=10_000.0,
                    records_extracted=6,
                    health_metrics=HealthMetrics(
                        record_count=6,
                        rolling_median=6.0,
                        key_overlap=1.0,
                        required_fill_rate=1.0,
                    ),
                ),
            )
            # Stale 'running' runs left behind by a crash.
            RunRepository.insert(
                conn,
                _make_run("run_stale_1", "src_1", status="running", started_at=t1),
            )
            RunRepository.insert(
                conn,
                _make_run("run_stale_2", "src_1", status="running", started_at=t2),
            )

        await db.run(seed_runs)

        swept_count = await db.run(
            lambda conn: RunRepository.sweep_stale_running(conn, finished_at=sweep_at)
        )
        assert swept_count == 2

        # Second sweep is a no-op.
        assert await db.run(lambda conn: RunRepository.sweep_stale_running(conn, sweep_at)) == 0

        def inspect_runs(
            conn: sqlite3.Connection,
        ) -> tuple[RunRow | None, RunRow | None, RunRow | None]:
            return (
                RunRepository.get(conn, "run_ok"),
                RunRepository.get(conn, "run_stale_1"),
                RunRepository.get(conn, "run_stale_2"),
            )

        ok_run, stale_1, stale_2 = await db.run(inspect_runs)
        assert ok_run is not None
        assert ok_run.status == "ok"
        assert ok_run.finished_at == t1
        assert ok_run.duration_ms == 10_000.0
        assert ok_run.error_message is None
        assert ok_run.health_metrics is not None
        assert ok_run.health_metrics.record_count == 6

        assert stale_1 is not None
        assert stale_1.status == "interrupted"
        assert stale_1.finished_at == sweep_at
        assert stale_1.duration_ms == 35_000.0
        assert stale_1.error_message is not None and stale_1.error_message.strip() != ""

        assert stale_2 is not None
        assert stale_2.status == "interrupted"
        assert stale_2.finished_at == sweep_at
        assert stale_2.duration_ms == 25_000.0
        assert stale_2.error_message is not None and stale_2.error_message.strip() != ""

        # Naive finished_at is rejected; backward clock skew clamps finished_at >= started_at.
        with pytest.raises(ValueError, match="timezone-aware"):
            await db.run(
                lambda conn: RunRepository.sweep_stale_running(
                    conn, finished_at=datetime(2026, 6, 1, 12, 1, 0)
                )
            )

        future_start = t0 + timedelta(hours=1)
        await db.run(
            lambda conn: RunRepository.insert(
                conn, _make_run("run_skewed", "src_1", status="running", started_at=future_start)
            )
        )
        assert (
            await db.run(lambda conn: RunRepository.sweep_stale_running(conn, finished_at=sweep_at))
            == 1
        )
        skewed = await db.run(lambda conn: RunRepository.get(conn, "run_skewed"))
        assert skewed is not None
        assert skewed.status == "interrupted"
        assert skewed.finished_at == future_start
        assert skewed.duration_ms == 0.0
    finally:
        await db.close()


async def test_repository_query_filters_bounds_and_empty_pages(tmp_path: Path) -> None:
    db = Database(tmp_path / "bounds.db")
    await db.initialize()
    try:
        t0 = _BASE_TS

        def check_queries(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(conn, _make_source("src_empty", created_at=t0))
            SourceRepository.insert(
                conn, _make_source("src_other", name="Other", created_at=t0 + timedelta(seconds=1))
            )
            assert [s.source_id for s in SourceRepository.list_all(conn)] == [
                "src_empty",
                "src_other",
            ]
            assert SourceRepository.get_active_record_counts(conn) == {}

            empty_rec_page = RecordRepository.list_paginated(conn, "src_empty")
            assert empty_rec_page.items == []
            assert empty_rec_page.total_count == 0
            assert empty_rec_page.next_cursor is None

            empty_evt_page = ChangeEventRepository.list_paginated(conn, "src_empty")
            assert empty_evt_page.items == []
            assert empty_evt_page.total_count == 0
            assert empty_evt_page.next_cursor is None

            assert RecordRepository.list_all(conn, "src_empty", status="gone") == []
            assert ChangeEventRepository.list_for_run(conn, "run_missing") == []
            assert RunRepository.list_for_source(conn, "src_empty") == []

            for bad_limit in (0, -5, True):
                with pytest.raises(ValueError, match="limit"):
                    RecordRepository.list_paginated(conn, "src_empty", limit=bad_limit)
                with pytest.raises(ValueError, match="limit"):
                    ChangeEventRepository.list_paginated(conn, "src_empty", limit=bad_limit)
                with pytest.raises(ValueError, match="limit"):
                    RunRepository.recent_healthy_record_counts(conn, "src_empty", limit=bad_limit)

            with pytest.raises(ValueError, match="status"):
                RecordRepository.list_paginated(
                    conn,
                    "src_empty",
                    status="invalid",  # type: ignore[arg-type]
                )

            with pytest.raises(LookupError):
                RunRepository.update(conn, _make_run("run_missing", "src_empty"))

        await db.run(check_queries)
    finally:
        await db.close()


async def test_run_repository_latest_update_and_recent_healthy_counts(tmp_path: Path) -> None:
    db = Database(tmp_path / "run_queries.db")
    await db.initialize()
    try:
        t0 = _BASE_TS

        def seed_and_query(
            conn: sqlite3.Connection,
        ) -> tuple[RunRow | None, list[int], list[int]]:
            SourceRepository.insert(conn, _make_source("src_1", created_at=t0))
            assert RunRepository.latest_for_source(conn, "src_1") is None
            assert RunRepository.recent_healthy_record_counts(conn, "src_1") == []

            # Insert running then update to ok.
            running = _make_run("run_1", "src_1", status="running", started_at=t0)
            RunRepository.insert(conn, running)
            completed = RunRow(
                run_id="run_1",
                source_id="src_1",
                spec_version=1,
                status="ok",
                started_at=t0,
                finished_at=t0 + timedelta(seconds=2),
                duration_ms=2000.0,
                records_extracted=10,
                changes_detected=0,
                health_metrics=HealthMetrics(record_count=10, required_fill_rate=1.0),
            )
            RunRepository.update(conn, completed)

            # Mix healthy and non-healthy statuses.
            RunRepository.insert(
                conn,
                _make_run(
                    "run_2",
                    "src_1",
                    status="fetch_error",
                    started_at=t0 + timedelta(minutes=1),
                    finished_at=t0 + timedelta(minutes=1, seconds=1),
                    duration_ms=1000.0,
                    records_extracted=0,
                    error_message="HTTP 429",
                ),
            )
            RunRepository.insert(
                conn,
                _make_run(
                    "run_3",
                    "src_1",
                    status="ok",
                    started_at=t0 + timedelta(minutes=2),
                    finished_at=t0 + timedelta(minutes=2, seconds=2),
                    duration_ms=2000.0,
                    records_extracted=12,
                ),
            )
            RunRepository.insert(
                conn,
                _make_run(
                    "run_4",
                    "src_1",
                    status="quarantined",
                    started_at=t0 + timedelta(minutes=3),
                    finished_at=t0 + timedelta(minutes=3, seconds=1),
                    duration_ms=1000.0,
                    records_extracted=1,
                ),
            )
            RunRepository.insert(
                conn,
                _make_run(
                    "run_5",
                    "src_1",
                    status="ok",
                    started_at=t0 + timedelta(minutes=4),
                    finished_at=t0 + timedelta(minutes=4, seconds=3),
                    duration_ms=3000.0,
                    records_extracted=14,
                ),
            )
            RunRepository.insert(
                conn,
                _make_run(
                    "run_6",
                    "src_1",
                    status="needs_attention",
                    started_at=t0 + timedelta(minutes=5),
                    finished_at=t0 + timedelta(minutes=5, seconds=1),
                    duration_ms=1000.0,
                    records_extracted=0,
                    error_message="Key drift detected",
                ),
            )

            latest = RunRepository.latest_for_source(conn, "src_1")
            all_healthy = RunRepository.recent_healthy_record_counts(conn, "src_1", limit=10)
            top_two = RunRepository.recent_healthy_record_counts(conn, "src_1", 2)
            return latest, all_healthy, top_two

        latest, all_healthy, top_two = await db.run(seed_and_query)
        assert latest is not None
        assert latest.run_id == "run_6"
        assert latest.status == "needs_attention"
        assert latest.error_message == "Key drift detected"
        assert all_healthy == [14, 12, 10]
        assert top_two == [14, 12]
    finally:
        await db.close()


async def test_source_spec_and_snapshot_repositories_full_lifecycle(tmp_path: Path) -> None:
    db = Database(tmp_path / "lifecycle.db")
    await db.initialize()
    try:
        t0 = _BASE_TS
        t1 = t0 + timedelta(minutes=5)
        t2 = t0 + timedelta(minutes=10)

        def exercise(conn: sqlite3.Connection) -> None:
            src = _make_source("src_1", created_at=t0)
            SourceRepository.insert(conn, src)
            assert src.is_stale is False

            spec_v1 = _make_spec(version=1)
            spec_v2 = _make_spec(version=2)
            SourceSpecRepository.insert(conn, "src_1", spec_v1, created_at=t0)
            SourceSpecRepository.insert(conn, "src_1", spec_v2, created_at=t1)

            assert SourceSpecRepository.get_active(conn, "src_1") == spec_v1
            assert len(SourceSpecRepository.list_for_source(conn, "src_1")) == 2

            # Update source to v2 and suspect health state.
            updated = src.model_copy(
                update={
                    "active_spec_version": 2,
                    "health_state": "suspect",
                    "consecutive_suspect_runs": 1,
                    "baseline_established": True,
                    "last_healthy_bundle_id": "bnd_1",
                    "last_run_at": t1,
                    "last_healthy_at": t0,
                    "updated_at": t1,
                }
            )
            SourceRepository.update(conn, updated)
            loaded = SourceRepository.get(conn, "src_1")
            assert loaded == updated
            assert loaded is not None and loaded.is_stale is True
            assert SourceSpecRepository.get_active(conn, "src_1") == spec_v2

            # Updating non-existent source raises LookupError.
            with pytest.raises(LookupError):
                SourceRepository.update(conn, _make_source("src_ghost", created_at=t0))

            # Snapshots insert, pin, newest-first list, delete_many.
            b1 = _make_bundle("bnd_1", "src_1", fetched_at=t0)
            b2 = _make_bundle("bnd_2", "src_1", fetched_at=t1)
            b3 = _make_bundle("bnd_3", "src_1", fetched_at=t2)
            row1 = SnapshotRepository.insert(conn, b1, pinned=False)
            assert isinstance(row1, SnapshotRow)
            assert row1.pinned is False
            SnapshotRepository.insert(conn, b2, pinned=True)
            SnapshotRepository.insert(conn, b3, pinned=False)

            listed = SnapshotRepository.list_for_source(conn, "src_1")
            assert [s.bundle_id for s in listed] == ["bnd_3", "bnd_2", "bnd_1"]

            assert SnapshotRepository.set_pinned(conn, "bnd_1", pinned=True) is True
            assert SnapshotRepository.set_pinned(conn, "bnd_missing", pinned=True) is False
            reloaded_1 = SnapshotRepository.get(conn, "bnd_1")
            assert reloaded_1 is not None and reloaded_1.pinned is True

            assert SnapshotRepository.delete_many(conn, []) == 0
            assert SnapshotRepository.delete_many(conn, ["bnd_3", "bnd_missing"]) == 1
            assert [s.bundle_id for s in SnapshotRepository.list_for_source(conn, "src_1")] == [
                "bnd_2",
                "bnd_1",
            ]

            # Deleting source cascades to specs and snapshots.
            assert SourceRepository.delete(conn, "src_1") is True
            assert SourceRepository.delete(conn, "src_1") is False
            assert SourceRepository.get(conn, "src_1") is None
            assert SourceSpecRepository.list_for_source(conn, "src_1") == []
            assert SnapshotRepository.list_for_source(conn, "src_1") == []

        await db.run(exercise)
    finally:
        await db.close()


def _b64url_json(payload: object) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def test_cursor_helpers_and_invalid_cursor_errors(tmp_path: Path) -> None:
    rec_cursor = encode_record_cursor("SCH-02\x1fİstanbul")
    assert decode_record_cursor(rec_cursor) == ("active", 2147483647, "SCH-02\x1fİstanbul")

    evt_cursor = encode_change_event_cursor(
        created_at=_BASE_TS, event_id="01ARZ3NDEKTSV4RRFFQ69G5FA1"
    )
    decoded_ts, decoded_id = decode_change_event_cursor(evt_cursor)
    assert decoded_ts == _BASE_TS
    assert decoded_id == "01ARZ3NDEKTSV4RRFFQ69G5FA1"

    bad_cursors = [
        "",
        "   ",
        "not!valid@base64",
        "a",  # invalid base64 length mod 4 == 1
        base64.urlsafe_b64encode(b"\xff\xfe").decode("ascii").rstrip("="),
        base64.urlsafe_b64encode(b"{truncated").decode("ascii").rstrip("="),
        _b64url_json(["not", "a", "dict"]),
        _b64url_json({"v": 1, "t": "records", "k": "SCH-01"}),  # legacy v1 records cursor
        _b64url_json({"v": 2, "t": "records", "k": "SCH-01"}),  # missing status
        _b64url_json({"v": 3, "t": "records", "s": "active", "k": "SCH-01"}),
        _b64url_json({"v": True, "t": "records", "s": "active", "k": "SCH-01"}),
        _b64url_json({"v": 3, "t": "records", "s": "active", "p": 0, "k": "   "}),
        _b64url_json({"v": 3, "t": "records", "s": "active", "p": 0, "k": "SCH-01", "x": 1}),
        _b64url_json({"v": 3, "t": "records", "s": "active", "p": -1, "k": "SCH-01"}),
        _b64url_json({"v": 3, "t": "records", "s": "active", "p": True, "k": "SCH-01"}),
        _b64url_json({"v": 2, "t": "records", "s": "active", "k": "SCH-01"}),
        _b64url_json({"v": 1, "t": "change_events", "c": "not-a-ts", "e": "evt_1"}),
        _b64url_json(
            {"v": 1, "t": "change_events", "c": "2026-06-01T12:00:00", "e": "evt_1"}  # naive
        ),
        _b64url_json({"v": 1, "t": "change_events", "c": format_sqlite_utc(_BASE_TS), "e": ""}),
    ]

    for bad in bad_cursors:
        with pytest.raises(InvalidCursorError):
            decode_record_cursor(bad)
        with pytest.raises(InvalidCursorError):
            decode_change_event_cursor(bad)

    # Cross-type cursors are strictly rejected.
    with pytest.raises(InvalidCursorError):
        decode_record_cursor(evt_cursor)
    with pytest.raises(InvalidCursorError):
        decode_change_event_cursor(rec_cursor)

    # Repositories propagate InvalidCursorError on malformed or wrong-type cursors.
    conn = open_connection(tmp_path / "cursor_err.db")
    try:
        run_migrations(conn)
        SourceRepository.insert(conn, _make_source("src_1"))
        conn.commit()
        with pytest.raises(InvalidCursorError):
            RecordRepository.list_paginated(conn, "src_1", cursor="corrupted!!!")
        with pytest.raises(InvalidCursorError):
            RecordRepository.list_paginated(conn, "src_1", cursor=evt_cursor)
        with pytest.raises(InvalidCursorError):
            ChangeEventRepository.list_paginated(conn, "src_1", cursor=rec_cursor)
    finally:
        conn.close()


def test_row_models_validation_immutability_and_run_result_conversion() -> None:
    src = _make_source("src_1", health_state="needs_attention")
    assert src.is_stale is True
    with pytest.raises(ValidationError):
        src.name = "mutated"  # type: ignore[misc]

    # Naive datetimes rejected on row models.
    with pytest.raises(ValidationError):
        SourceRow(
            source_id="src_naive",
            name="Naive",
            seed_url="https://example.org/naive",
            created_at=datetime(2026, 6, 1, 12, 0, 0),
            updated_at=_BASE_TS,
        )

    # Running RunRow cannot set finished_at or duration_ms; conversion to RunResult rejected.
    running = _make_run("run_1", status="running")
    with pytest.raises(ValueError, match="running"):
        running.to_run_result()

    with pytest.raises(ValidationError):
        RunRow(
            run_id="run_bad",
            source_id="src_1",
            spec_version=1,
            status="running",
            started_at=_BASE_TS,
            finished_at=_BASE_TS,
        )

    # Completed RunRow round-trips with RunResult cleanly.
    result = RunResult(
        run_id="run_done",
        source_id="src_1",
        spec_version=1,
        status="ok",
        started_at=_BASE_TS,
        finished_at=_BASE_TS + timedelta(seconds=5),
        duration_ms=5000.0,
        records_extracted=6,
        changes_detected=2,
        health_metrics=HealthMetrics(record_count=6, required_fill_rate=1.0),
    )
    row = RunRow.from_run_result(result)
    assert row.to_run_result() == result


def test_repositories_module_never_commits_rolls_back_or_imports_api() -> None:
    repo_path = Path(__file__).resolve().parents[1] / "faren" / "storage" / "repositories.py"
    tree = ast.parse(repo_path.read_text(encoding="utf-8"), filename=str(repo_path))

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            assert node.func.attr not in {"commit", "rollback"}, (
                f"Repository method must never call .{node.func.attr}()"
            )
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("faren.api"), (
                    f"faren.storage must never import {alias.name}"
                )
        if isinstance(node, ast.ImportFrom) and node.module is not None:
            assert not node.module.startswith("faren.api"), (
                f"faren.storage must never import from {node.module}"
            )
