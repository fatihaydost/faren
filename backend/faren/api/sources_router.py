"""M1 REST routes for inspecting monitored sources, records, change events, and manual runs."""

from __future__ import annotations

import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request

from faren.api.dto import (
    ChangeEventDTO,
    ChangeEventsListResponse,
    RecordDTO,
    RecordsListResponse,
    RunTriggerRequest,
    RunTriggerResponse,
    SourceDetailDTO,
    SourceSummaryDTO,
)
from faren.radar.models import HealthState
from faren.sources.orchestrator import (
    RunAlreadyInProgressError,
    SourceNotFoundError,
    SourceRunOrchestrator,
)
from faren.storage.db import Database
from faren.storage.repositories import (
    ChangeEventRepository,
    InvalidCursorError,
    RecordRepository,
    RunRepository,
    SourceRepository,
    SourceSpecRepository,
)

DEFAULT_PAGE_LIMIT: int = 50
MAX_PAGE_LIMIT: int = 200


def _require_db(request: Request) -> Database:
    db: Database | None = getattr(request.app.state, "db", None)
    if db is None:
        raise HTTPException(status_code=503, detail="Database is not initialized")
    return db


def _require_orchestrator(request: Request) -> SourceRunOrchestrator:
    orchestrator: SourceRunOrchestrator | None = getattr(request.app.state, "orchestrator", None)
    if orchestrator is None:
        raise HTTPException(status_code=503, detail="Run orchestrator is not initialized")
    return orchestrator


def create_sources_router() -> APIRouter:
    """Create the FastAPI router exposing the 5 M1 source inspection and run trigger routes."""
    router = APIRouter(tags=["sources"])

    @router.get("/api/sources", response_model=list[SourceSummaryDTO])
    async def list_sources(request: Request) -> list[SourceSummaryDTO]:
        db = _require_db(request)

        def _load_sources(conn: sqlite3.Connection) -> list[SourceSummaryDTO]:
            sources = SourceRepository.list_all(conn)
            active_counts = SourceRepository.get_active_record_counts(conn)
            summaries: list[SourceSummaryDTO] = []
            for source in sources:
                if source.active_spec_version is None:
                    raise SourceNotFoundError(
                        source.source_id,
                        f"Active SourceSpec (version None) not found "
                        f"for source {source.source_id!r}",
                    )
                active_spec = SourceSpecRepository.get(
                    conn,
                    source.source_id,
                    source.active_spec_version,
                )
                if active_spec is None:
                    raise SourceNotFoundError(
                        source.source_id,
                        f"Active SourceSpec (version {source.active_spec_version}) not found "
                        f"for source {source.source_id!r}",
                    )
                latest_run = RunRepository.latest_for_source(conn, source.source_id)
                summaries.append(
                    SourceSummaryDTO(
                        source_id=source.source_id,
                        name=source.name,
                        seed_url=active_spec.fetch_plan.seed_urls[0],
                        active_spec_version=source.active_spec_version,
                        graduation_state=source.graduation_state,
                        health_state=source.health_state,
                        is_stale=source.is_stale,
                        baseline_established=source.baseline_established,
                        consecutive_suspect_runs=source.consecutive_suspect_runs,
                        active_record_count=active_counts.get(source.source_id, 0),
                        last_run_at=source.last_run_at,
                        last_healthy_at=source.last_healthy_at,
                        last_run_status=latest_run.status if latest_run is not None else None,
                    )
                )
            return summaries

        try:
            return await db.run(_load_sources)
        except SourceNotFoundError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.get(
        "/api/sources/{source_id}",
        response_model=SourceDetailDTO,
        responses={404: {"description": "Source or active SourceSpec not found."}},
    )
    async def get_source(source_id: str, request: Request) -> SourceDetailDTO:
        db = _require_db(request)

        def _load_detail(conn: sqlite3.Connection) -> SourceDetailDTO | None:
            source = SourceRepository.get(conn, source_id)
            if source is None or source.active_spec_version is None:
                return None
            active_spec = SourceSpecRepository.get(
                conn,
                source.source_id,
                source.active_spec_version,
            )
            if active_spec is None:
                return None
            active_count = SourceRepository.get_active_record_count(conn, source.source_id)
            latest_run = RunRepository.latest_for_source(conn, source.source_id)
            return SourceDetailDTO(
                source_id=source.source_id,
                name=source.name,
                seed_url=active_spec.fetch_plan.seed_urls[0],
                active_spec_version=source.active_spec_version,
                graduation_state=source.graduation_state,
                health_state=source.health_state,
                is_stale=source.is_stale,
                baseline_established=source.baseline_established,
                consecutive_suspect_runs=source.consecutive_suspect_runs,
                active_record_count=active_count,
                last_run_at=source.last_run_at,
                last_healthy_at=source.last_healthy_at,
                record_schema=active_spec.record_schema,
                record_key=list(active_spec.record_key),
                last_run_status=latest_run.status if latest_run is not None else None,
                last_error_message=latest_run.error_message if latest_run is not None else None,
            )

        detail = await db.run(_load_detail)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Source not found: {source_id!r}")
        return detail

    @router.get(
        "/api/sources/{source_id}/records",
        response_model=RecordsListResponse,
        responses={404: {"description": "Source not found."}},
    )
    async def list_source_records(
        source_id: str,
        request: Request,
        status: Annotated[Literal["active", "gone", "all"], Query()] = "all",
        limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
        cursor: Annotated[str | None, Query()] = None,
    ) -> RecordsListResponse:
        db = _require_db(request)

        def _load_records(conn: sqlite3.Connection) -> RecordsListResponse | None:
            source = SourceRepository.get(conn, source_id)
            if source is None:
                return None
            page = RecordRepository.list_paginated(
                conn,
                source.source_id,
                status=status,
                limit=limit,
                cursor=cursor,
            )
            return RecordsListResponse(
                source_id=source.source_id,
                is_stale=source.is_stale,
                records=[
                    RecordDTO(
                        record_key=rec.record_key,
                        data=rec.data,
                        status=rec.status,
                        first_seen=rec.first_seen,
                        last_seen=rec.last_seen,
                    )
                    for rec in page.items
                ],
                total_count=page.total_count,
                next_cursor=page.next_cursor,
            )

        try:
            response = await db.run(_load_records)
        except InvalidCursorError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if response is None:
            raise HTTPException(status_code=404, detail=f"Source not found: {source_id!r}")
        return response

    @router.get(
        "/api/sources/{source_id}/change-events",
        response_model=ChangeEventsListResponse,
        responses={404: {"description": "Source not found."}},
    )
    async def list_source_change_events(
        source_id: str,
        request: Request,
        limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_PAGE_LIMIT,
        cursor: Annotated[str | None, Query()] = None,
    ) -> ChangeEventsListResponse:
        db = _require_db(request)

        def _load_events(conn: sqlite3.Connection) -> ChangeEventsListResponse | None:
            source = SourceRepository.get(conn, source_id)
            if source is None:
                return None
            page = ChangeEventRepository.list_paginated(
                conn,
                source.source_id,
                limit=limit,
                cursor=cursor,
            )
            return ChangeEventsListResponse(
                source_id=source.source_id,
                events=[
                    ChangeEventDTO(
                        event_id=evt.event_id,
                        source_id=evt.source_id,
                        run_id=evt.run_id,
                        record_key=evt.record_key,
                        kind=evt.kind,
                        changed_fields=evt.changed_fields,
                        before=evt.before,
                        after=evt.after,
                        quarantined=evt.quarantined,
                        created_at=evt.created_at,
                    )
                    for evt in page.items
                ],
                total_count=page.total_count,
                next_cursor=page.next_cursor,
            )

        try:
            response = await db.run(_load_events)
        except InvalidCursorError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if response is None:
            raise HTTPException(status_code=404, detail=f"Source not found: {source_id!r}")
        return response

    @router.post(
        "/api/sources/{source_id}/run",
        response_model=RunTriggerResponse,
        responses={
            404: {"description": "Source or active SourceSpec not found."},
            409: {"description": "A run is already in progress for this source."},
        },
    )
    async def trigger_source_run(
        source_id: str,
        body: RunTriggerRequest,
        request: Request,
    ) -> RunTriggerResponse:
        _ = body
        db = _require_db(request)
        orchestrator = _require_orchestrator(request)

        try:
            run_result = await orchestrator.run_source(source_id)
        except SourceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RunAlreadyInProgressError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        health_state: HealthState
        if run_result.health_metrics is not None:
            health_state = run_result.health_metrics.health_state
        else:
            source_row = await db.run(lambda conn: SourceRepository.get(conn, source_id))
            health_state = source_row.health_state if source_row is not None else "healthy"

        return RunTriggerResponse(
            run_id=run_result.run_id,
            source_id=run_result.source_id,
            status=run_result.status,
            records_extracted=run_result.records_extracted,
            changes_detected=run_result.changes_detected,
            health_state=health_state,
            is_stale=health_state != "healthy",
            duration_ms=run_result.duration_ms,
        )

    return router


__all__ = [
    "DEFAULT_PAGE_LIMIT",
    "MAX_PAGE_LIMIT",
    "create_sources_router",
]
