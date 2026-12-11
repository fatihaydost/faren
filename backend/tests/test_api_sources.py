"""Tests for M1 sources REST API, read-only GET guarantee, startup sweep, and concurrency."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from faren.api.app import create_app
from faren.api.dto import (
    ChangeEventsListResponse,
    HealthResponse,
    RecordsListResponse,
    RunTriggerResponse,
    SourceDetailDTO,
    SourceSummaryDTO,
)
from faren.browser.fetcher import BrowserFetcher
from faren.fetch.dispatcher import AcquisitionDispatcher
from faren.fetch.http_fetcher import FetchedDocument, FetchError, Tier1HttpFetcher
from faren.fetch.snapshot_store import SnapshotStore
from faren.fetch.ssrf import FAREN_DEV_LOOPBACK_ORIGINS_ENV, FetchPolicy
from faren.radar.models import ChangeEvent, ChangeKind
from faren.records.models import Record
from faren.sandbox.builtin_runner import BuiltinExtractorRunner
from faren.sandbox.dispatcher import DispatchingSandboxRunner
from faren.sandbox.docker_runner import DockerSandboxRunner
from faren.sources.builtin_extractors import build_fixture_announcements_spec
from faren.sources.models import FetchPlan
from faren.sources.orchestrator import SourceRunOrchestrator
from faren.storage.db import Database
from faren.storage.repositories import (
    ChangeEventRepository,
    RecordRepository,
    RunRepository,
    RunRow,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.testing.forbidden_llm import ForbiddenLLM

_SAMPLE_HTML = (
    b"<html><body><section id='announcements-list'>"
    b"<article class='announcement-card' data-id='ann-01'>"
    b"<h3 class='announcement-title'><a class='announcement-link' href='/a/1'>Alpha Grant</a></h3>"
    b"<span class='announcement-deadline'>2026-07-01</span>"
    b"<span class='announcement-stipend'>1500</span>"
    b"</article>"
    b"<article class='announcement-card' data-id='ann-02'>"
    b"<h3 class='announcement-title'><a class='announcement-link' href='/a/2'>Beta Grant</a></h3>"
    b"<span class='announcement-deadline'>2026-08-01</span>"
    b"<span class='announcement-stipend'>2000</span>"
    b"</article>"
    b"</section></body></html>"
)

_JSON_WRITE_HEADERS: dict[str, str] = {
    "Origin": "http://localhost:5173",
    "Content-Type": "application/json",
}


@asynccontextmanager
async def _lifespan_client(
    app: FastAPI,
    *,
    base_url: str = "http://127.0.0.1:8000",
) -> AsyncIterator[httpx.AsyncClient]:
    """Run FastAPI lifespan and yield a localhost AsyncClient."""
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=base_url) as client,
    ):
        yield client


def _make_sample_doc(url: str, payload: bytes = _SAMPLE_HTML) -> FetchedDocument:
    return FetchedDocument(
        url=url,
        status_code=200,
        content_type="text/html; charset=utf-8",
        raw_bytes=payload,
        sha256=hashlib.sha256(payload).hexdigest(),
    )


async def test_all_get_endpoints_are_strictly_read_only_and_cursor_paginated(
    tmp_path: Path,
) -> None:
    """All GET endpoints succeed under PRAGMA query_only=ON and paginate cleanly via cursors."""
    db_file = tmp_path / "readonly.db"
    app = create_app(db_path=db_file)
    base_time = datetime(2026, 5, 1, 10, 0, 0, tzinfo=UTC)

    async with _lifespan_client(app) as client:
        db: Database = app.state.db
        spec_alpha = build_fixture_announcements_spec("http://127.0.0.1:8765/alpha")
        spec_beta = build_fixture_announcements_spec("http://127.0.0.1:8765/beta")

        def _seed(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_alpha",
                    name="Alpha Scholarships",
                    seed_url="http://127.0.0.1:8765/alpha",
                    active_spec_version=1,
                    graduation_state="probation",
                    health_state="suspect",
                    baseline_established=True,
                    consecutive_suspect_runs=2,
                    last_run_at=base_time + timedelta(minutes=20),
                    last_healthy_at=base_time + timedelta(minutes=5),
                    created_at=base_time,
                    updated_at=base_time + timedelta(minutes=20),
                ),
            )
            SourceSpecRepository.insert(conn, "src_alpha", spec_alpha, created_at=base_time)

            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_beta",
                    name="Beta Scholarships",
                    seed_url="http://127.0.0.1:8765/beta",
                    active_spec_version=1,
                    graduation_state="exploring",
                    health_state="healthy",
                    baseline_established=False,
                    consecutive_suspect_runs=0,
                    created_at=base_time + timedelta(seconds=1),
                    updated_at=base_time + timedelta(seconds=1),
                ),
            )
            SourceSpecRepository.insert(conn, "src_beta", spec_beta, created_at=base_time)

            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_01",
                    source_id="src_alpha",
                    spec_version=1,
                    status="ok",
                    started_at=base_time + timedelta(minutes=4),
                    finished_at=base_time + timedelta(minutes=5),
                    duration_ms=1000.0,
                    records_extracted=5,
                    changes_detected=0,
                ),
            )
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_02",
                    source_id="src_alpha",
                    spec_version=1,
                    status="extract_error",
                    started_at=base_time + timedelta(minutes=19),
                    finished_at=base_time + timedelta(minutes=20),
                    duration_ms=420.5,
                    records_extracted=0,
                    changes_detected=0,
                    error_message="Selector section#announcements-list missing",
                ),
            )

            records = [
                Record(
                    record_key=f"rec-{idx:02d}",
                    data={"id": f"rec-{idx:02d}", "title": f"Grant {idx}"},
                    status="active" if idx in (1, 3, 5) else "gone",
                    first_seen=base_time,
                    last_seen=base_time + timedelta(minutes=idx),
                )
                for idx in range(1, 6)
            ]
            RecordRepository.upsert_many(conn, "src_alpha", records)

            # Identical timestamps on evt_02 and evt_03 exercise tie-breaking cursor order
            event_specs: list[tuple[str, datetime, ChangeKind, str | None, list[str]]] = [
                ("evt_01", base_time + timedelta(minutes=1), "new", "rec-01", []),
                ("evt_02", base_time + timedelta(minutes=2), "new", "rec-02", []),
                ("evt_03", base_time + timedelta(minutes=2), "changed", "rec-02", ["title"]),
                ("evt_04", base_time + timedelta(minutes=3), "gone", "rec-04", []),
                ("evt_05", base_time + timedelta(minutes=4), "incident", None, []),
            ]
            events = [
                ChangeEvent(
                    event_id=evt_id,
                    source_id="src_alpha",
                    run_id="run_01",
                    record_key=rec_key,
                    kind=kind,
                    changed_fields=changed_fields,
                    before={"title": "Old"} if kind == "changed" else None,
                    after={"title": "New"} if kind in ("new", "changed", "incident") else None,
                    quarantined=(kind == "incident"),
                    created_at=created_at,
                )
                for evt_id, created_at, kind, rec_key, changed_fields in event_specs
            ]
            ChangeEventRepository.insert_many(conn, events)

        await db.run(_seed)

        # Enforce SQLite read-only mode on the single writer connection!
        await db.run(lambda conn: conn.execute("PRAGMA query_only=ON;"))
        with pytest.raises(sqlite3.OperationalError):
            await db.run(lambda conn: conn.execute("DELETE FROM sources"))

        # 1. GET /api/health
        health_resp = await client.get("/api/health")
        assert health_resp.status_code == 200
        health = HealthResponse.model_validate(health_resp.json())
        assert health.status == "ok"
        assert health.db_journal_mode == "wal"

        # 2. GET /api/sources
        sources_resp = await client.get("/api/sources")
        assert sources_resp.status_code == 200
        summaries = [SourceSummaryDTO.model_validate(item) for item in sources_resp.json()]
        assert [s.source_id for s in summaries] == ["src_alpha", "src_beta"]
        assert summaries[0].seed_url == "http://127.0.0.1:8765/alpha"
        assert summaries[0].active_record_count == 3
        assert summaries[0].is_stale is True
        assert summaries[0].consecutive_suspect_runs == 2
        assert summaries[0].last_run_status == "extract_error"
        assert summaries[1].seed_url == "http://127.0.0.1:8765/beta"
        assert summaries[1].active_record_count == 0
        assert summaries[1].is_stale is False
        assert summaries[1].last_run_status is None

        # 3. GET /api/sources/{source_id}
        detail_alpha_resp = await client.get("/api/sources/src_alpha")
        assert detail_alpha_resp.status_code == 200
        detail_alpha = SourceDetailDTO.model_validate(detail_alpha_resp.json())
        assert detail_alpha.source_id == "src_alpha"
        assert detail_alpha.seed_url == "http://127.0.0.1:8765/alpha"
        assert detail_alpha.record_key == ["id"]
        assert detail_alpha.record_schema is not None
        assert len(detail_alpha.record_schema.fields) == 6
        assert detail_alpha.active_record_count == 3
        assert detail_alpha.is_stale is True
        assert detail_alpha.last_run_status == "extract_error"
        assert detail_alpha.last_error_message == "Selector section#announcements-list missing"

        detail_beta_resp = await client.get("/api/sources/src_beta")
        assert detail_beta_resp.status_code == 200
        detail_beta = SourceDetailDTO.model_validate(detail_beta_resp.json())
        assert detail_beta.last_run_status is None
        assert detail_beta.last_error_message is None
        assert detail_beta.is_stale is False

        # 4. GET /api/sources/{source_id}/records cursor pagination (all, active, gone)
        collected_keys: list[str] = []
        records_cursor: str | None = None
        first_records_cursor: str | None = None
        page_count = 0
        while True:
            params: dict[str, str | int] = {"limit": 2}
            if records_cursor is not None:
                params["cursor"] = records_cursor
            rec_resp = await client.get("/api/sources/src_alpha/records", params=params)
            assert rec_resp.status_code == 200
            page = RecordsListResponse.model_validate(rec_resp.json())
            assert page.source_id == "src_alpha"
            assert page.is_stale is True
            assert page.total_count == 5
            collected_keys.extend(rec.record_key for rec in page.records)
            page_count += 1
            if first_records_cursor is None:
                first_records_cursor = page.next_cursor
            records_cursor = page.next_cursor
            if records_cursor is None:
                break
        assert page_count == 3
        assert collected_keys == ["rec-01", "rec-03", "rec-05", "rec-02", "rec-04"]
        assert first_records_cursor is not None

        active_resp = await client.get(
            "/api/sources/src_alpha/records",
            params={"status": "active", "limit": 2},
        )
        assert active_resp.status_code == 200
        active_p1 = RecordsListResponse.model_validate(active_resp.json())
        assert active_p1.total_count == 3
        assert [r.record_key for r in active_p1.records] == ["rec-01", "rec-03"]
        assert active_p1.next_cursor is not None

        active_resp2 = await client.get(
            "/api/sources/src_alpha/records",
            params={"status": "active", "limit": 2, "cursor": active_p1.next_cursor},
        )
        assert active_resp2.status_code == 200
        active_p2 = RecordsListResponse.model_validate(active_resp2.json())
        assert [r.record_key for r in active_p2.records] == ["rec-05"]
        assert active_p2.next_cursor is None

        gone_resp = await client.get("/api/sources/src_alpha/records", params={"status": "gone"})
        assert gone_resp.status_code == 200
        gone_page = RecordsListResponse.model_validate(gone_resp.json())
        assert gone_page.total_count == 2
        assert [r.record_key for r in gone_page.records] == ["rec-02", "rec-04"]
        assert gone_page.next_cursor is None

        # 5. GET /api/sources/{source_id}/change-events cursor pagination (newest-first)
        collected_event_ids: list[str] = []
        evt_cursor: str | None = None
        first_evt_cursor: str | None = None
        evt_pages = 0
        while True:
            evt_params: dict[str, str | int] = {"limit": 2}
            if evt_cursor is not None:
                evt_params["cursor"] = evt_cursor
            evt_resp = await client.get("/api/sources/src_alpha/change-events", params=evt_params)
            assert evt_resp.status_code == 200
            evt_page = ChangeEventsListResponse.model_validate(evt_resp.json())
            assert evt_page.source_id == "src_alpha"
            assert evt_page.total_count == 5
            collected_event_ids.extend(e.event_id for e in evt_page.events)
            evt_pages += 1
            if first_evt_cursor is None:
                first_evt_cursor = evt_page.next_cursor
            evt_cursor = evt_page.next_cursor
            if evt_cursor is None:
                break
        assert evt_pages == 3
        assert collected_event_ids == ["evt_05", "evt_04", "evt_03", "evt_02", "evt_01"]
        assert first_evt_cursor is not None

        # 6. Error mapping: 404 unknown source, 422 bad/cross-endpoint cursor & bad bounds
        for missing_path in (
            "/api/sources/unknown_id",
            "/api/sources/unknown_id/records",
            "/api/sources/unknown_id/change-events",
        ):
            missing_resp = await client.get(missing_path)
            assert missing_resp.status_code == 404

        assert (
            await client.get("/api/sources/src_alpha/records", params={"cursor": "bad!!!cursor"})
        ).status_code == 422
        assert (
            await client.get(
                "/api/sources/src_alpha/records",
                params={"cursor": first_evt_cursor},
            )
        ).status_code == 422
        assert (
            await client.get(
                "/api/sources/src_alpha/change-events",
                params={"cursor": "bad!!!cursor"},
            )
        ).status_code == 422
        assert (
            await client.get(
                "/api/sources/src_alpha/change-events",
                params={"cursor": first_records_cursor},
            )
        ).status_code == 422
        assert (
            await client.get("/api/sources/src_alpha/records", params={"limit": 0})
        ).status_code == 422
        assert (
            await client.get("/api/sources/src_alpha/records", params={"limit": 201})
        ).status_code == 422
        assert (
            await client.get("/api/sources/src_alpha/records", params={"status": "bogus"})
        ).status_code == 422
        assert (
            await client.get("/api/sources/src_alpha/change-events", params={"limit": 0})
        ).status_code == 422
        assert (
            await client.get("/api/sources/src_alpha/change-events", params={"limit": 201})
        ).status_code == 422


async def test_lifespan_startup_sweeps_stale_running_rows_and_exposes_dev_loopback_allow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Startup sweeps stale 'running' rows to 'interrupted', exposes allowlist, refuses self-port."""  # noqa: E501
    db_file = tmp_path / "sweep.db"
    now = datetime(2026, 5, 1, 9, 0, 0, tzinfo=UTC)

    # Pre-seed DB with one completed 'ok' run and one crashed stale 'running' run
    seed_db = Database(db_file)
    await seed_db.initialize()
    try:
        spec = build_fixture_announcements_spec("http://127.0.0.1:8765/announcements")

        def _seed_stale(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_crashed",
                    name="Crashed Source",
                    seed_url="http://127.0.0.1:8765/announcements",
                    active_spec_version=1,
                    created_at=now,
                    updated_at=now,
                ),
            )
            SourceSpecRepository.insert(conn, "src_crashed", spec, created_at=now)
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_ok",
                    source_id="src_crashed",
                    spec_version=1,
                    status="ok",
                    started_at=now,
                    finished_at=now + timedelta(seconds=2),
                    duration_ms=2000.0,
                    records_extracted=3,
                    changes_detected=0,
                ),
            )
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_stale",
                    source_id="src_crashed",
                    spec_version=1,
                    status="running",
                    started_at=now + timedelta(minutes=5),
                ),
            )

        await seed_db.run(_seed_stale)
    finally:
        await seed_db.close()

    monkeypatch.setenv(
        FAREN_DEV_LOOPBACK_ORIGINS_ENV,
        "127.0.0.1:8766,[::1]:8765,127.0.0.1:8765",
    )
    app = create_app(db_path=db_file, bind_port=8000)
    with caplog.at_level(logging.WARNING, logger="faren.api.app"):
        async with _lifespan_client(app) as client:
            health_resp = await client.get("/api/health")
            assert health_resp.status_code == 200
            health = HealthResponse.model_validate(health_resp.json())
            assert health.dev_loopback_allow == [
                "127.0.0.1:8765",
                "127.0.0.1:8766",
                "[::1]:8765",
            ]

            detail_resp = await client.get("/api/sources/src_crashed")
            assert detail_resp.status_code == 200
            detail = SourceDetailDTO.model_validate(detail_resp.json())
            assert detail.last_run_status == "interrupted"
            assert detail.last_error_message is not None

            runs = await app.state.db.run(
                lambda conn: (
                    RunRepository.get(conn, "run_stale"),
                    RunRepository.get(conn, "run_ok"),
                )
            )
            stale_after, ok_after = runs
            assert stale_after is not None
            assert stale_after.status == "interrupted"
            assert stale_after.finished_at is not None
            assert stale_after.duration_ms is not None and stale_after.duration_ms >= 0.0
            assert stale_after.error_message is not None
            assert ok_after is not None
            assert ok_after.status == "ok"

    assert any("FAREN_DEV_LOOPBACK_ORIGINS" in rec.message for rec in caplog.records)

    # Self-port in FAREN_DEV_LOOPBACK_ORIGINS fails startup while openapi() stays disk-free
    monkeypatch.setenv(FAREN_DEV_LOOPBACK_ORIGINS_ENV, "127.0.0.1:8081")
    uncreated_db = tmp_path / "never_opened" / "faren.db"
    env_conflict_app = create_app(db_path=uncreated_db, bind_port=8081)
    assert "/api/sources" in env_conflict_app.openapi()["paths"]
    assert not uncreated_db.exists()

    with pytest.raises(ValueError, match="8081"):
        async with env_conflict_app.router.lifespan_context(env_conflict_app):
            pass
    assert not uncreated_db.exists()

    # Explicit FetchPolicy containing self bind_port also fails startup
    monkeypatch.delenv(FAREN_DEV_LOOPBACK_ORIGINS_ENV, raising=False)
    explicit_conflict_app = create_app(
        db_path=tmp_path / "explicit_conflict.db",
        bind_port=8082,
        fetch_policy=FetchPolicy(dev_loopback_allow=frozenset({("::1", 8082)})),
    )
    with pytest.raises(ValueError, match="8082"):
        async with explicit_conflict_app.router.lifespan_context(explicit_conflict_app):
            pass


async def test_post_run_returns_404_for_unknown_and_409_for_concurrent_run(
    tmp_path: Path,
) -> None:
    """POST /run returns 404 for unknown source, 409 on overlap, 422 on extra body, 200 on ok/fetch_error."""  # noqa: E501
    db_file = tmp_path / "concurrent.db"
    app = create_app(db_path=db_file, llm=ForbiddenLLM())

    started_event = asyncio.Event()
    release_event = asyncio.Event()

    class _BlockingFetcher:
        async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
            started_event.set()
            await release_event.wait()
            return [_make_sample_doc(plan.seed_urls[0])]

    async with _lifespan_client(app) as client:
        # Unknown source -> 404
        unknown_resp = await client.post(
            "/api/sources/src_does_not_exist/run",
            headers=_JSON_WRITE_HEADERS,
            content=b"{}",
        )
        assert unknown_resp.status_code == 404

        # Extra body fields rejected by frozen extra="forbid" RunTriggerRequest -> 422
        extra_body_resp = await client.post(
            "/api/sources/src_does_not_exist/run",
            headers=_JSON_WRITE_HEADERS,
            content=b'{"unexpected": true}',
        )
        assert extra_body_resp.status_code == 422

        # Seed real source and swap in blocking fetcher on real SourceRunOrchestrator
        now = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
        spec = build_fixture_announcements_spec("http://127.0.0.1:8765/announcements")

        def _seed(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_live",
                    name="Live Source",
                    seed_url="http://127.0.0.1:8765/announcements",
                    active_spec_version=1,
                    graduation_state="scripted",
                    created_at=now,
                    updated_at=now,
                ),
            )
            SourceSpecRepository.insert(conn, "src_live", spec, created_at=now)

        await app.state.db.run(_seed)
        app.state.orchestrator = SourceRunOrchestrator(
            db=app.state.db,
            fetcher=_BlockingFetcher(),
            snapshot_store=app.state.snapshot_store,
            sandbox_runner=app.state.sandbox_runner,
            event_publisher=app.state.event_bus,
            llm=ForbiddenLLM(),
        )

        # Start first run and wait until it is actively in flight
        first_task = asyncio.create_task(
            client.post(
                "/api/sources/src_live/run",
                headers=_JSON_WRITE_HEADERS,
                content=b"{}",
            )
        )
        await asyncio.wait_for(started_event.wait(), timeout=2.0)

        # Second overlapping trigger must fail fast with 409 Conflict (Review Focus #4)
        second_resp = await client.post(
            "/api/sources/src_live/run",
            headers=_JSON_WRITE_HEADERS,
            content=b"{}",
        )
        assert second_resp.status_code == 409
        assert "already in progress" in second_resp.json()["detail"].lower()

        # Unblock first run -> 200 OK with persisted records
        release_event.set()
        first_resp = await first_task
        assert first_resp.status_code == 200
        trigger_result = RunTriggerResponse.model_validate(first_resp.json())
        assert trigger_result.source_id == "src_live"
        assert trigger_result.status == "ok"
        assert trigger_result.records_extracted == 2
        assert trigger_result.changes_detected == 0
        assert trigger_result.health_state == "healthy"
        assert trigger_result.is_stale is False
        assert trigger_result.duration_ms >= 0.0

        # Confirm records and detail reflect the committed run
        recs_resp = await client.get("/api/sources/src_live/records")
        assert recs_resp.status_code == 200
        recs_page = RecordsListResponse.model_validate(recs_resp.json())
        assert recs_page.total_count == 2
        assert [r.record_key for r in recs_page.records] == ["ann-01", "ann-02"]

        # Verify fetch_error path (where RunResult.health_metrics is None) preserves health_state
        class _FailingFetcher:
            async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
                raise FetchError(code="http_status", url=plan.seed_urls[0], status_code=503)

        def _mark_suspect(conn: sqlite3.Connection) -> None:
            row = SourceRepository.get(conn, "src_live")
            assert row is not None
            SourceRepository.update(
                conn,
                row.model_copy(update={"health_state": "suspect", "consecutive_suspect_runs": 1}),
            )

        await app.state.db.run(_mark_suspect)
        app.state.orchestrator = SourceRunOrchestrator(
            db=app.state.db,
            fetcher=_FailingFetcher(),
            snapshot_store=app.state.snapshot_store,
            sandbox_runner=app.state.sandbox_runner,
            event_publisher=app.state.event_bus,
            llm=ForbiddenLLM(),
        )
        fetch_err_resp = await client.post(
            "/api/sources/src_live/run",
            headers=_JSON_WRITE_HEADERS,
            content=b"{}",
        )
        assert fetch_err_resp.status_code == 200
        fetch_err_payload = RunTriggerResponse.model_validate(fetch_err_resp.json())
        assert fetch_err_payload.status == "fetch_error"
        assert fetch_err_payload.records_extracted == 0
        assert fetch_err_payload.health_state == "suspect"
        assert fetch_err_payload.is_stale is True

        # GET /api/sources exposes last_run_status == "fetch_error" on summary cards too
        list_after_fe_resp = await client.get("/api/sources")
        assert list_after_fe_resp.status_code == 200
        summaries_after_fe = [
            SourceSummaryDTO.model_validate(item) for item in list_after_fe_resp.json()
        ]
        assert len(summaries_after_fe) == 1
        assert summaries_after_fe[0].source_id == "src_live"
        assert summaries_after_fe[0].last_run_status == "fetch_error"


async def test_lifespan_wires_production_stack_with_forbidden_llm_and_snapshot_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lifespan wires Tier1HttpFetcher, SnapshotStore, DispatchingSandboxRunner, and Orchestrator."""  # noqa: E501
    monkeypatch.delenv(FAREN_DEV_LOOPBACK_ORIGINS_ENV, raising=False)
    db_file = tmp_path / "prod_wire.db"
    custom_snapshots = tmp_path / "custom_snapshots"
    app = create_app(
        db_path=db_file,
        snapshot_dir=custom_snapshots,
        llm=ForbiddenLLM(),
    )

    # Disk-free before lifespan startup
    assert not db_file.exists()
    assert not custom_snapshots.exists()

    async with _lifespan_client(app) as client:
        assert isinstance(app.state.fetcher, AcquisitionDispatcher)
        assert isinstance(app.state.fetcher.http_fetcher, Tier1HttpFetcher)
        assert isinstance(app.state.fetcher.browser_fetcher, BrowserFetcher)
        assert isinstance(app.state.snapshot_store, SnapshotStore)
        assert app.state.snapshot_store.base_dir == custom_snapshots.resolve()
        assert isinstance(app.state.sandbox_runner, DispatchingSandboxRunner)
        assert isinstance(app.state.sandbox_runner.builtin_runner, BuiltinExtractorRunner)
        assert isinstance(app.state.sandbox_runner.code_runner, DockerSandboxRunner)
        assert isinstance(app.state.orchestrator, SourceRunOrchestrator)

        # Seed a source pointing at a non-allowlisted loopback URL; real SSRF guard blocks it
        now = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
        spec = build_fixture_announcements_spec("http://127.0.0.1:8765/announcements")

        def _seed(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_ssrf",
                    name="Blocked Loopback",
                    seed_url="http://127.0.0.1:8765/announcements",
                    active_spec_version=1,
                    graduation_state="scripted",
                    created_at=now,
                    updated_at=now,
                ),
            )
            SourceSpecRepository.insert(conn, "src_ssrf", spec, created_at=now)

        await app.state.db.run(_seed)

        run_resp = await client.post(
            "/api/sources/src_ssrf/run",
            headers=_JSON_WRITE_HEADERS,
            content=b"{}",
        )
        assert run_resp.status_code == 200
        run_payload = RunTriggerResponse.model_validate(run_resp.json())
        assert run_payload.status == "fetch_error"
        assert run_payload.health_state == "healthy"
        assert run_payload.is_stale is False

        detail_resp = await client.get("/api/sources/src_ssrf")
        assert detail_resp.status_code == 200
        detail = SourceDetailDTO.model_validate(detail_resp.json())
        assert detail.last_run_status == "fetch_error"
        assert detail.last_error_message is not None
        assert "ssrf_blocked" in detail.last_error_message

        list_resp = await client.get("/api/sources")
        assert list_resp.status_code == 200
        list_summaries = [SourceSummaryDTO.model_validate(item) for item in list_resp.json()]
        assert len(list_summaries) == 1
        assert list_summaries[0].source_id == "src_ssrf"
        assert list_summaries[0].last_run_status == "fetch_error"
