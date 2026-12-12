"""M3 REST routes for multi-source Radars, Analyst Briefs, Web Alerts, and Feedback."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Body, HTTPException, Query, Request, Response
from pydantic import ValidationError

from faren.api.dto import (
    AlertDTO,
    AlertLinkDTO,
    AlertReadAllRequest,
    AlertReadRequest,
    AlertsListResponse,
    AlertsReadAllResponse,
    BriefDTO,
    BriefItemScoreDTO,
    BriefsListResponse,
    FeedbackCreateRequest,
    FeedbackDTO,
    FeedbackListResponse,
    RadarBatchRunRequest,
    RadarBatchStartResponse,
    RadarCreateRequest,
    RadarDetailDTO,
    RadarsListResponse,
    RadarSummaryDTO,
    RadarUpdateRequest,
)
from faren.api.sources_router import build_source_summary_dto
from faren.ids import new_ulid
from faren.radar.batch_runner import (
    RadarBatchAlreadyRunningError,
    RadarBatchService,
    RadarNotFoundError,
)
from faren.storage.db import Database
from faren.storage.repositories import (
    AlertRepository,
    AlertRow,
    ChangeEventRepository,
    FeedbackRepository,
    FeedbackRow,
    InvalidCursorError,
    RadarBriefRepository,
    RadarBriefRow,
    RadarRepository,
    RadarRow,
    RadarStats,
    RadarStatus,
    RecordRepository,
    SourceRepository,
)
from faren.urls import is_safe_clickable_http_url

logger = logging.getLogger(__name__)

DEFAULT_BRIEFS_LIMIT: int = 50
DEFAULT_ALERTS_LIMIT: int = 50
DEFAULT_FEEDBACK_LIMIT: int = 200
MAX_PAGE_LIMIT: int = 200
MAX_FEEDBACK_LIMIT: int = 500
RECENT_RADAR_BRIEFS_LIMIT: int = 20

_EMPTY_RADAR_RUN_REQUEST: RadarBatchRunRequest = RadarBatchRunRequest()
_EMPTY_ALERT_READ_REQUEST: AlertReadRequest = AlertReadRequest()
_EMPTY_ALERT_READ_ALL_REQUEST: AlertReadAllRequest = AlertReadAllRequest()


class _RouteNotFoundError(Exception):
    """Internal transaction-boundary error mapped to HTTP 404."""


class _RouteConflictError(Exception):
    """Internal transaction-boundary error mapped to HTTP 409."""


def _require_db(request: Request) -> Database:
    db: Database | None = getattr(request.app.state, "db", None)
    if db is None:
        raise HTTPException(status_code=503, detail="Database is not initialized")
    return db


def _require_batch_service(request: Request) -> RadarBatchService:
    service: RadarBatchService | None = getattr(request.app.state, "radar_batch_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="Radar batch service is not initialized")
    return service


def _validate_optional_query_id(value: str | None, name: str) -> str | None:
    if value is None:
        return None
    if not value.strip():
        raise HTTPException(status_code=422, detail=f"{name} must not be empty or whitespace-only")
    return value


def _resolve_live_probation_badge(conn: sqlite3.Connection, row: RadarBriefRow) -> str | None:
    """Compute a live ``Doğrulama k/N`` badge for a still-pending brief with no alert yet."""
    candidate_ids: list[str] = []
    if row.source_id is not None:
        candidate_ids.append(row.source_id)
    for sid in row.source_ids:
        if sid not in candidate_ids:
            candidate_ids.append(sid)
    for sid in candidate_ids:
        src = SourceRepository.get(conn, sid)
        if src is not None and src.graduation_state == "probation":
            return f"Doğrulama {src.probation_verified_runs}/{src.probation_required_runs}"
    return None


def build_brief_dto(
    conn: sqlite3.Connection,
    row: RadarBriefRow,
    *,
    probation_badges_by_brief: Mapping[str, str] | None = None,
) -> BriefDTO:
    """Project a persisted ``RadarBriefRow`` into ``BriefDTO``."""
    parsed_items: list[BriefItemScoreDTO] = []
    for idx, raw_item in enumerate(row.items):
        candidate_item: Any = raw_item
        if isinstance(raw_item, Mapping):
            raw_url = raw_item.get("url")
            if raw_url is not None and not is_safe_clickable_http_url(raw_url):
                candidate_item = dict(raw_item)
                candidate_item["url"] = None
        try:
            parsed_items.append(BriefItemScoreDTO.model_validate(candidate_item))
        except ValidationError:
            logger.warning(
                "Skipping malformed scored item %d on brief %s",
                idx,
                row.brief_id,
            )

    badge: str | None
    if probation_badges_by_brief is not None:
        badge = probation_badges_by_brief.get(row.brief_id)
    else:
        badge = AlertRepository.get_probation_badges_by_brief_ids(conn, [row.brief_id]).get(
            row.brief_id
        )
    if badge is None and row.status == "pending":
        badge = _resolve_live_probation_badge(conn, row)

    return BriefDTO(
        brief_id=row.brief_id,
        radar_id=row.radar_id,
        source_id=row.source_id,
        run_id=row.run_id,
        status=row.status,
        headline=row.headline,
        summary=row.summary,
        items=parsed_items,
        source_ids=list(row.source_ids),
        change_event_ids=list(row.change_event_ids),
        model_used=row.analyst_model,
        llm_calls=row.llm_calls,
        total_tokens=row.total_tokens,
        probation_badge=badge,
        created_at=row.created_at,
    )


def _build_brief_dtos(conn: sqlite3.Connection, rows: Sequence[RadarBriefRow]) -> list[BriefDTO]:
    if not rows:
        return []
    badges = AlertRepository.get_probation_badges_by_brief_ids(
        conn,
        [row.brief_id for row in rows],
    )
    return [build_brief_dto(conn, row, probation_badges_by_brief=badges) for row in rows]


def build_alert_dto(row: AlertRow) -> AlertDTO:
    """Project a persisted ``AlertRow`` into ``AlertDTO``."""
    parsed_links: list[AlertLinkDTO] = []
    for idx, raw_link in enumerate(row.links):
        try:
            parsed_links.append(AlertLinkDTO.model_validate(raw_link))
        except ValidationError:
            logger.warning(
                "Skipping malformed link %d on alert %s",
                idx,
                row.alert_id,
            )
    return AlertDTO(
        alert_id=row.alert_id,
        brief_id=row.brief_id,
        radar_id=row.radar_id,
        source_id=row.source_id,
        run_id=row.run_id,
        severity=row.severity,
        title=row.title,
        body=row.body,
        links=parsed_links,
        probation_badge=row.probation_badge,
        read_at=row.read_at,
        created_at=row.created_at,
    )


def build_feedback_dto(row: FeedbackRow) -> FeedbackDTO:
    """Project a persisted ``FeedbackRow`` into ``FeedbackDTO``."""
    return FeedbackDTO(
        feedback_id=row.feedback_id,
        source_id=row.source_id,
        record_key=row.record_key,
        event_id=row.event_id,
        brief_id=row.brief_id,
        vote=row.vote,
        note=row.note,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def build_radar_summary_dto(
    row: RadarRow,
    *,
    stats: RadarStats,
    batch_running: bool,
) -> RadarSummaryDTO:
    """Project a persisted ``RadarRow`` and its computed ``RadarStats`` into ``RadarSummaryDTO``."""
    return RadarSummaryDTO(
        radar_id=row.radar_id,
        name=row.name,
        description=row.description,
        status=row.status,
        enabled=row.status == "active",
        member_count=stats.member_count,
        unread_alert_count=stats.unread_alert_count,
        latest_brief_at=stats.latest_brief_at,
        latest_brief_headline=stats.latest_brief_headline,
        batch_running=batch_running,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def build_radar_detail_dto(
    conn: sqlite3.Connection,
    row: RadarRow,
    *,
    batch_running: bool,
) -> RadarDetailDTO:
    """Project a persisted ``RadarRow`` with member sources and recent briefs into ``RadarDetailDTO``."""  # noqa: E501
    stats = RadarRepository.get_stats_map(conn).get(row.radar_id, RadarStats())
    members = SourceRepository.list_by_radar(conn, row.radar_id)
    active_counts = SourceRepository.get_active_record_counts(conn)
    source_dtos = [
        build_source_summary_dto(
            conn,
            member,
            active_record_count=active_counts.get(member.source_id, 0),
        )
        for member in members
    ]
    recent_rows, _ = RadarBriefRepository.list_page(
        conn,
        radar_id=row.radar_id,
        limit=RECENT_RADAR_BRIEFS_LIMIT,
    )
    return RadarDetailDTO(
        radar_id=row.radar_id,
        name=row.name,
        description=row.description,
        status=row.status,
        enabled=row.status == "active",
        member_count=stats.member_count,
        unread_alert_count=stats.unread_alert_count,
        latest_brief_at=stats.latest_brief_at,
        latest_brief_headline=stats.latest_brief_headline,
        batch_running=batch_running,
        created_at=row.created_at,
        updated_at=row.updated_at,
        sources=source_dtos,
        recent_briefs=_build_brief_dtos(conn, recent_rows),
    )


def _check_source_assignments_tx(
    conn: sqlite3.Connection,
    source_ids: Sequence[str],
    *,
    target_radar_id: str | None,
    active_radar_ids: frozenset[str],
) -> None:
    """Verify every source exists (404) and none is moving off an active-batch Radar (409)."""
    for sid in source_ids:
        src = SourceRepository.get(conn, sid)
        if src is None:
            raise _RouteNotFoundError(f"Source not found: {sid!r}")
        if (
            src.radar_id is not None
            and src.radar_id != target_radar_id
            and src.radar_id in active_radar_ids
        ):
            raise _RouteConflictError(
                f"Cannot reassign source {sid!r} while Radar {src.radar_id!r} "
                "has an active batch run"
            )


def create_radars_router() -> APIRouter:
    """Create the FastAPI router exposing M3 Radar, Brief, Alert, and Feedback routes."""
    router = APIRouter()

    @router.get("/api/radars", response_model=RadarsListResponse, tags=["radars"])
    async def list_radars(request: Request) -> RadarsListResponse:
        db = _require_db(request)
        batch_service: RadarBatchService | None = getattr(
            request.app.state, "radar_batch_service", None
        )
        active_radar_ids = (
            batch_service.active_radar_ids if batch_service is not None else frozenset()
        )

        def _load(conn: sqlite3.Connection) -> RadarsListResponse:
            radars = RadarRepository.list_all(conn)
            stats_map = RadarRepository.get_stats_map(conn)
            return RadarsListResponse(
                radars=[
                    build_radar_summary_dto(
                        row,
                        stats=stats_map.get(row.radar_id, RadarStats()),
                        batch_running=row.radar_id in active_radar_ids,
                    )
                    for row in radars
                ]
            )

        return await db.run(_load)

    @router.post(
        "/api/radars",
        status_code=201,
        response_model=RadarDetailDTO,
        tags=["radars"],
        responses={
            404: {"description": "One or more requested source_ids do not exist."},
            409: {
                "description": (
                    "Cannot reassign a source whose current Radar has an active batch run."
                )
            },
        },
    )
    async def create_radar(
        body: RadarCreateRequest,
        request: Request,
    ) -> RadarDetailDTO:
        db = _require_db(request)
        batch_service: RadarBatchService | None = getattr(
            request.app.state, "radar_batch_service", None
        )
        active_radar_ids = (
            batch_service.active_radar_ids if batch_service is not None else frozenset()
        )
        now = datetime.now(UTC)
        radar_id = f"rad_{new_ulid()}"

        def _create_tx(conn: sqlite3.Connection) -> RadarDetailDTO:
            if body.source_ids:
                _check_source_assignments_tx(
                    conn,
                    body.source_ids,
                    target_radar_id=radar_id,
                    active_radar_ids=active_radar_ids,
                )
            row = RadarRow(
                radar_id=radar_id,
                name=body.name,
                description=body.description,
                status="active",
                created_at=now,
                updated_at=now,
            )
            RadarRepository.insert(conn, row)
            if body.source_ids:
                SourceRepository.set_radar_members(conn, radar_id, body.source_ids, now=now)
            return build_radar_detail_dto(conn, row, batch_running=False)

        try:
            return await db.run(_create_tx)
        except _RouteNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except _RouteConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get(
        "/api/radars/{radar_id}",
        response_model=RadarDetailDTO,
        tags=["radars"],
        responses={404: {"description": "Radar not found."}},
    )
    async def get_radar(radar_id: str, request: Request) -> RadarDetailDTO:
        db = _require_db(request)
        batch_service: RadarBatchService | None = getattr(
            request.app.state, "radar_batch_service", None
        )
        batch_running = (
            batch_service.is_batch_running(radar_id) if batch_service is not None else False
        )

        def _load(conn: sqlite3.Connection) -> RadarDetailDTO | None:
            row = RadarRepository.get(conn, radar_id)
            if row is None:
                return None
            return build_radar_detail_dto(conn, row, batch_running=batch_running)

        detail = await db.run(_load)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Radar not found: {radar_id!r}")
        return detail

    @router.patch(
        "/api/radars/{radar_id}",
        response_model=RadarDetailDTO,
        tags=["radars"],
        responses={
            404: {"description": "Radar or requested source not found."},
            409: {
                "description": (
                    "Radar (or a moved source's current Radar) has an active batch run."
                )
            },
        },
    )
    async def update_radar(
        radar_id: str,
        body: RadarUpdateRequest,
        request: Request,
    ) -> RadarDetailDTO:
        db = _require_db(request)
        batch_service: RadarBatchService | None = getattr(
            request.app.state, "radar_batch_service", None
        )
        active_radar_ids = (
            batch_service.active_radar_ids if batch_service is not None else frozenset()
        )
        if radar_id in active_radar_ids:
            raise HTTPException(
                status_code=409,
                detail=f"Cannot modify Radar {radar_id!r} while a batch run is in progress",
            )
        now = datetime.now(UTC)

        def _update_tx(conn: sqlite3.Connection) -> RadarDetailDTO:
            existing = RadarRepository.get(conn, radar_id)
            if existing is None:
                raise _RouteNotFoundError(f"Radar not found: {radar_id!r}")

            if body.source_ids is not None:
                _check_source_assignments_tx(
                    conn,
                    body.source_ids,
                    target_radar_id=radar_id,
                    active_radar_ids=active_radar_ids,
                )

            new_status: RadarStatus
            if body.status is not None:
                new_status = body.status
            elif body.enabled is not None:
                new_status = "active" if body.enabled else "paused"
            else:
                new_status = existing.status

            updated = existing.model_copy(
                update={
                    "name": body.name if body.name is not None else existing.name,
                    "description": (
                        body.description if body.description is not None else existing.description
                    ),
                    "status": new_status,
                    "updated_at": max(now, existing.created_at, existing.updated_at),
                }
            )
            RadarRepository.update(conn, updated)
            if body.source_ids is not None:
                SourceRepository.set_radar_members(conn, radar_id, body.source_ids, now=now)
            return build_radar_detail_dto(conn, updated, batch_running=False)

        try:
            return await db.run(_update_tx)
        except _RouteNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except _RouteConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.delete(
        "/api/radars/{radar_id}",
        status_code=204,
        response_class=Response,
        tags=["radars"],
        responses={
            404: {"description": "Radar not found."},
            409: {"description": "Radar has an active batch run in progress."},
        },
    )
    async def delete_radar(radar_id: str, request: Request) -> Response:
        db = _require_db(request)
        batch_service: RadarBatchService | None = getattr(
            request.app.state, "radar_batch_service", None
        )
        if batch_service is not None and batch_service.is_batch_running(radar_id):
            raise HTTPException(
                status_code=409,
                detail=f"Cannot delete Radar {radar_id!r} while a batch run is in progress",
            )

        deleted = await db.run(lambda conn: RadarRepository.delete(conn, radar_id))
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Radar not found: {radar_id!r}")
        return Response(status_code=204)

    @router.post(
        "/api/radars/{radar_id}/run",
        status_code=202,
        response_model=RadarBatchStartResponse,
        tags=["radars"],
        responses={
            404: {"description": "Radar not found."},
            409: {"description": "A manual batch run is already in progress for this Radar."},
        },
    )
    async def trigger_radar_batch_run(
        radar_id: str,
        request: Request,
        body: Annotated[RadarBatchRunRequest, Body()] = _EMPTY_RADAR_RUN_REQUEST,
    ) -> RadarBatchStartResponse:
        _ = body
        batch_service = _require_batch_service(request)
        try:
            result = await batch_service.start_batch(radar_id)
        except RadarNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RadarBatchAlreadyRunningError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        return RadarBatchStartResponse(
            radar_id=result.radar_id,
            status="accepted",
            accepted_source_ids=list(result.accepted_source_ids),
            skipped_source_ids=list(result.skipped_source_ids),
            started_at=result.started_at,
        )

    @router.get(
        "/api/briefs",
        response_model=BriefsListResponse,
        tags=["briefs"],
        responses={400: {"description": "Malformed pagination cursor."}},
    )
    async def list_briefs(
        request: Request,
        radar_id: Annotated[str | None, Query(min_length=1)] = None,
        source_id: Annotated[str | None, Query(min_length=1)] = None,
        limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_BRIEFS_LIMIT,
        cursor: Annotated[str | None, Query()] = None,
    ) -> BriefsListResponse:
        db = _require_db(request)
        valid_radar_id = _validate_optional_query_id(radar_id, "radar_id")
        valid_source_id = _validate_optional_query_id(source_id, "source_id")

        def _load(conn: sqlite3.Connection) -> BriefsListResponse:
            rows, next_cursor = RadarBriefRepository.list_page(
                conn,
                radar_id=valid_radar_id,
                source_id=valid_source_id,
                limit=limit,
                cursor=cursor,
            )
            return BriefsListResponse(
                items=_build_brief_dtos(conn, rows),
                next_cursor=next_cursor,
            )

        try:
            return await db.run(_load)
        except InvalidCursorError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get(
        "/api/alerts",
        response_model=AlertsListResponse,
        tags=["alerts"],
        responses={400: {"description": "Malformed pagination cursor."}},
    )
    async def list_alerts(
        request: Request,
        radar_id: Annotated[str | None, Query(min_length=1)] = None,
        unread_only: Annotated[bool, Query()] = False,
        limit: Annotated[int, Query(ge=1, le=MAX_PAGE_LIMIT)] = DEFAULT_ALERTS_LIMIT,
        cursor: Annotated[str | None, Query()] = None,
    ) -> AlertsListResponse:
        db = _require_db(request)
        valid_radar_id = _validate_optional_query_id(radar_id, "radar_id")

        def _load(conn: sqlite3.Connection) -> AlertsListResponse:
            rows, next_cursor = AlertRepository.list_page(
                conn,
                radar_id=valid_radar_id,
                unread_only=unread_only,
                limit=limit,
                cursor=cursor,
            )
            unread_count = AlertRepository.count_unread(conn, radar_id=valid_radar_id)
            return AlertsListResponse(
                items=[build_alert_dto(row) for row in rows],
                unread_count=unread_count,
                next_cursor=next_cursor,
            )

        try:
            return await db.run(_load)
        except InvalidCursorError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post(
        "/api/alerts/{alert_id}/read",
        response_model=AlertDTO,
        tags=["alerts"],
        responses={404: {"description": "Alert not found."}},
    )
    async def mark_alert_read(
        alert_id: str,
        request: Request,
        body: Annotated[AlertReadRequest, Body()] = _EMPTY_ALERT_READ_REQUEST,
    ) -> AlertDTO:
        _ = body
        db = _require_db(request)
        now = datetime.now(UTC)

        row = await db.run(lambda conn: AlertRepository.mark_read(conn, alert_id, read_at=now))
        if row is None:
            raise HTTPException(status_code=404, detail=f"Alert not found: {alert_id!r}")
        return build_alert_dto(row)

    @router.post(
        "/api/alerts/read-all",
        response_model=AlertsReadAllResponse,
        tags=["alerts"],
    )
    async def mark_all_alerts_read(
        request: Request,
        radar_id: Annotated[str | None, Query(min_length=1)] = None,
        body: Annotated[AlertReadAllRequest, Body()] = _EMPTY_ALERT_READ_ALL_REQUEST,
    ) -> AlertsReadAllResponse:
        _ = body
        db = _require_db(request)
        valid_radar_id = _validate_optional_query_id(radar_id, "radar_id")
        now = datetime.now(UTC)

        def _mark_tx(conn: sqlite3.Connection) -> AlertsReadAllResponse:
            updated_count = AlertRepository.mark_all_read(
                conn,
                read_at=now,
                radar_id=valid_radar_id,
            )
            unread_count = AlertRepository.count_unread(conn, radar_id=valid_radar_id)
            return AlertsReadAllResponse(
                updated_count=updated_count,
                unread_count=unread_count,
            )

        return await db.run(_mark_tx)

    @router.get(
        "/api/feedback",
        response_model=FeedbackListResponse,
        tags=["feedback"],
    )
    async def list_feedback(
        request: Request,
        source_id: Annotated[str | None, Query(min_length=1)] = None,
        radar_id: Annotated[str | None, Query(min_length=1)] = None,
        record_key: Annotated[str | None, Query(min_length=1)] = None,
        limit: Annotated[int, Query(ge=1, le=MAX_FEEDBACK_LIMIT)] = DEFAULT_FEEDBACK_LIMIT,
    ) -> FeedbackListResponse:
        db = _require_db(request)
        valid_source_id = _validate_optional_query_id(source_id, "source_id")
        valid_radar_id = _validate_optional_query_id(radar_id, "radar_id")
        valid_record_key = _validate_optional_query_id(record_key, "record_key")

        def _load(conn: sqlite3.Connection) -> FeedbackListResponse:
            rows = FeedbackRepository.list_filtered(
                conn,
                source_id=valid_source_id,
                radar_id=valid_radar_id,
                record_key=valid_record_key,
                limit=limit,
            )
            return FeedbackListResponse(items=[build_feedback_dto(row) for row in rows])

        return await db.run(_load)

    @router.post(
        "/api/feedback",
        response_model=FeedbackDTO,
        tags=["feedback"],
        responses={
            404: {
                "description": (
                    "Target record (source_id, record_key) or referenced event/brief not found."
                )
            }
        },
    )
    async def upsert_feedback(
        body: FeedbackCreateRequest,
        request: Request,
    ) -> FeedbackDTO:
        db = _require_db(request)
        now = datetime.now(UTC)

        def _upsert_tx(conn: sqlite3.Connection) -> FeedbackDTO:
            if RecordRepository.get(conn, body.source_id, body.record_key) is None:
                raise _RouteNotFoundError(
                    f"Record not found for source {body.source_id!r} and key {body.record_key!r}"
                )
            if body.event_id is not None:
                event = ChangeEventRepository.get(conn, body.event_id)
                if (
                    event is None
                    or event.source_id != body.source_id
                    or event.record_key != body.record_key
                ):
                    raise _RouteNotFoundError(f"ChangeEvent not found: {body.event_id!r}")
            if body.brief_id is not None:
                brief = RadarBriefRepository.get(conn, body.brief_id)
                if brief is None or (
                    brief.source_id != body.source_id and body.source_id not in brief.source_ids
                ):
                    raise _RouteNotFoundError(f"Brief not found: {body.brief_id!r}")

            row = FeedbackRow(
                feedback_id=f"fbk_{new_ulid()}",
                source_id=body.source_id,
                record_key=body.record_key,
                event_id=body.event_id,
                brief_id=body.brief_id,
                vote=body.vote,
                note=body.note,
                created_at=now,
                updated_at=now,
            )
            persisted = FeedbackRepository.upsert(conn, row)
            return build_feedback_dto(persisted)

        try:
            return await db.run(_upsert_tx)
        except _RouteNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.delete(
        "/api/feedback/{feedback_id}",
        status_code=204,
        response_class=Response,
        tags=["feedback"],
        responses={404: {"description": "Feedback not found."}},
    )
    async def delete_feedback(feedback_id: str, request: Request) -> Response:
        db = _require_db(request)
        deleted = await db.run(lambda conn: FeedbackRepository.delete_by_id(conn, feedback_id))
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Feedback not found: {feedback_id!r}")
        return Response(status_code=204)

    return router


__all__ = [
    "DEFAULT_ALERTS_LIMIT",
    "DEFAULT_BRIEFS_LIMIT",
    "DEFAULT_FEEDBACK_LIMIT",
    "MAX_FEEDBACK_LIMIT",
    "MAX_PAGE_LIMIT",
    "RECENT_RADAR_BRIEFS_LIMIT",
    "build_alert_dto",
    "build_brief_dto",
    "build_feedback_dto",
    "build_radar_detail_dto",
    "build_radar_summary_dto",
    "create_radars_router",
]
