"""REST routes for inspecting monitored sources, records, change events, and manual runs."""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import ValidationError

from faren.api.dto import (
    CanaryDiffRowDTO,
    ChangeEventDTO,
    ChangeEventsListResponse,
    ExploreCandidateSpecSummaryDTO,
    ExploreSessionDTO,
    ExtractorKind,
    LatestRunSummaryDTO,
    ProbationVerificationDTO,
    RecordDTO,
    RecordsListResponse,
    RepairAttemptSummaryDTO,
    RunTriggerRequest,
    RunTriggerResponse,
    SourceDetailDTO,
    SourceRebaselineRequest,
    SourceRebaselineResponse,
    SourceRepairStartResponse,
    SourceRepairTriggerRequest,
    SourceScheduleUpdateRequest,
    SourceSummaryDTO,
)
from faren.radar.batch_runner import RadarBatchService
from faren.radar.models import HealthState
from faren.sandbox.base import SandboxConfigurationError
from faren.sources.models import FetchTier, SourceSpec
from faren.sources.orchestrator import (
    RebaselineConflictError,
    RebaselineFetchError,
    RebaselineSandboxUnavailableError,
    RebaselineValidationError,
    RepairBuiltinUnsupportedError,
    RepairConflictError,
    RepairNotConfiguredError,
    RunAlreadyInProgressError,
    SourceNotFoundError,
    SourceNotReadyError,
    SourceRepairInProgressError,
    SourceRunOrchestrator,
)
from faren.sources.patch import url_changes_domain
from faren.storage.db import Database
from faren.storage.repositories import (
    ChangeEventRepository,
    ExploreSessionRepository,
    ExploreSessionRow,
    InvalidCursorError,
    ProbationVerificationRepository,
    ProbationVerificationRow,
    RadarRepository,
    RecordRepository,
    RepairAttemptRepository,
    RepairAttemptRow,
    RunRepository,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)

logger = logging.getLogger(__name__)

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


class _RouteNotFoundError(Exception):
    """Internal transaction-boundary error mapped to HTTP 404."""


class _RouteConflictError(Exception):
    """Internal transaction-boundary error mapped to HTTP 409."""


def build_probation_verification_dto(
    row: ProbationVerificationRow,
) -> ProbationVerificationDTO:
    """Project a persisted ``ProbationVerificationRow`` into ``ProbationVerificationDTO``."""
    diff_rows: list[CanaryDiffRowDTO] = []
    for idx, item in enumerate(row.diff_table or []):
        try:
            diff_rows.append(CanaryDiffRowDTO.model_validate(item))
        except ValidationError:
            logger.warning(
                "Skipping malformed diff_table entry %d on probation verification %s",
                idx,
                row.verification_id,
            )
    return ProbationVerificationDTO(
        verification_id=row.verification_id,
        source_id=row.source_id,
        spec_version=row.spec_version,
        run_id=row.run_id,
        bundle_id=row.bundle_id,
        record_set_fingerprint=row.record_set_fingerprint,
        outcome=row.outcome,
        overlap_score=row.overlap_score,
        grounded_canary_count=row.grounded_canary_count,
        canary_model=row.canary_model,
        used_distinct_model=row.used_distinct_model,
        llm_calls=row.llm_calls,
        total_tokens=row.total_tokens,
        diff_table=diff_rows,
        detail=row.detail or "",
        created_at=row.created_at,
    )


def build_explore_session_dto(row: ExploreSessionRow) -> ExploreSessionDTO:
    """Project a persisted ``ExploreSessionRow`` into ``ExploreSessionDTO`` (omitting raw code)."""
    candidate_summary: ExploreCandidateSpecSummaryDTO | None = None
    if row.candidate_spec is not None:
        candidate_seed_url = row.candidate_spec.fetch_plan.seed_urls[0]
        candidate_summary = ExploreCandidateSpecSummaryDTO(
            version=row.candidate_spec.version,
            record_schema=row.candidate_spec.record_schema,
            record_key=list(row.candidate_spec.record_key),
            expectations=row.candidate_spec.expectations,
            extractor_kind=row.candidate_spec.extractor.kind,
            fetch_tier=row.candidate_spec.fetch_plan.tier,
            domain_changed=url_changes_domain(row.seed_url, candidate_seed_url),
            candidate_seed_url=candidate_seed_url,
            summary=row.candidate_spec.summary,
        )
    return ExploreSessionDTO(
        session_id=row.session_id,
        source_id=row.source_id,
        state=row.state,
        goal=row.goal,
        feedback_note=row.feedback_note,
        confirm_schema_reset=row.confirm_schema_reset,
        snapshot_bundle_id=row.snapshot_bundle_id,
        candidate_spec=candidate_summary,
        preview_records=list(row.preview_records or []),
        preview_record_count=row.preview_record_count,
        explorer_model=row.explorer_model,
        turns_used=row.turns_used,
        total_tokens=row.total_tokens,
        failure_reason=row.failure_reason,
        started_at=row.created_at,
        finished_at=row.finished_at,
        updated_at=row.updated_at,
    )


def build_source_summary_dto(
    conn: sqlite3.Connection,
    source: SourceRow,
    *,
    active_record_count: int | None = None,
) -> SourceSummaryDTO:
    """Build ``SourceSummaryDTO`` for a source, supporting nullable ``active_spec_version``."""
    active_spec: SourceSpec | None = None
    if source.active_spec_version is not None:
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

    seed_url = active_spec.fetch_plan.seed_urls[0] if active_spec is not None else source.seed_url
    extractor_kind: ExtractorKind | None = (
        active_spec.extractor.kind if active_spec is not None else None
    )
    fetch_tier: FetchTier | None = active_spec.fetch_plan.tier if active_spec is not None else None
    count = (
        active_record_count
        if active_record_count is not None
        else SourceRepository.get_active_record_count(conn, source.source_id)
    )
    latest_run = RunRepository.latest_for_source(conn, source.source_id)
    latest_explore = ExploreSessionRepository.latest_for_source(conn, source.source_id)

    return SourceSummaryDTO(
        source_id=source.source_id,
        name=source.name,
        seed_url=seed_url,
        active_spec_version=source.active_spec_version,
        extractor_kind=extractor_kind,
        fetch_tier=fetch_tier,
        graduation_state=source.graduation_state,
        health_state=source.health_state,
        is_stale=source.is_stale,
        baseline_established=source.baseline_established,
        consecutive_suspect_runs=source.consecutive_suspect_runs,
        active_record_count=count,
        probation_verified_runs=source.probation_verified_runs,
        probation_required_runs=source.probation_required_runs,
        latest_explore_state=latest_explore.state if latest_explore is not None else None,
        last_run_at=source.last_run_at,
        last_healthy_at=source.last_healthy_at,
        last_run_status=latest_run.status if latest_run is not None else None,
        radar_id=source.radar_id,
        schedule_enabled=source.schedule_enabled,
        schedule_interval_s=source.schedule_interval_s,
        notify_on_gone=source.notify_on_gone,
        next_run_at=source.next_run_at,
        consecutive_fetch_errors=source.consecutive_fetch_errors,
    )


def build_repair_attempt_summary_dto(
    row: RepairAttemptRow,
) -> RepairAttemptSummaryDTO:
    """Project a persisted ``RepairAttemptRow`` into ``RepairAttemptSummaryDTO``."""
    return RepairAttemptSummaryDTO(
        attempt_id=row.attempt_id,
        from_spec_version=row.from_spec_version,
        to_spec_version=row.to_spec_version,
        trigger_reason=row.trigger_reason,
        attempt_number=row.attempt_number,
        status=row.status,
        shadow_overlap_score=row.shadow_overlap_score,
        shadow_fill_rate=row.shadow_fill_rate,
        shadow_record_count=row.shadow_record_count,
        model=row.model,
        detail=row.detail,
        llm_calls=row.llm_calls,
        total_tokens=row.total_tokens,
        duration_ms=row.duration_ms,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


def build_source_detail_dto(
    conn: sqlite3.Connection,
    source: SourceRow,
) -> SourceDetailDTO | None:
    """Build ``SourceDetailDTO`` for a source, returning ``None`` if active spec row is missing."""
    active_spec: SourceSpec | None = None
    if source.active_spec_version is not None:
        active_spec = SourceSpecRepository.get(
            conn,
            source.source_id,
            source.active_spec_version,
        )
        if active_spec is None:
            return None

    seed_url = active_spec.fetch_plan.seed_urls[0] if active_spec is not None else source.seed_url
    extractor_kind: ExtractorKind | None = (
        active_spec.extractor.kind if active_spec is not None else None
    )
    fetch_tier: FetchTier | None = active_spec.fetch_plan.tier if active_spec is not None else None
    active_count = SourceRepository.get_active_record_count(conn, source.source_id)
    latest_run = RunRepository.latest_for_source(conn, source.source_id)
    latest_explore = ExploreSessionRepository.latest_for_source(conn, source.source_id)

    raw_summary = ChangeEventRepository.latest_run_summary(
        conn,
        source.source_id,
        last_run_at=source.last_run_at,
    )
    latest_run_summary = (
        LatestRunSummaryDTO(
            new_count=raw_summary.new_count,
            changed_count=raw_summary.changed_count,
            gone_count=raw_summary.gone_count,
            total_events=(
                raw_summary.new_count + raw_summary.changed_count + raw_summary.gone_count
            ),
        )
        if raw_summary is not None
        else None
    )

    latest_failure_row = (
        ProbationVerificationRepository.latest_failure_for_source(
            conn,
            source.source_id,
            spec_version=source.active_spec_version,
        )
        if source.active_spec_version is not None
        else None
    )
    latest_probation_failure = (
        build_probation_verification_dto(latest_failure_row)
        if latest_failure_row is not None
        else None
    )
    latest_repair_row = RepairAttemptRepository.latest_for_source(conn, source.source_id)
    latest_repair_attempt = (
        build_repair_attempt_summary_dto(latest_repair_row)
        if latest_repair_row is not None
        else None
    )

    return SourceDetailDTO(
        source_id=source.source_id,
        name=source.name,
        seed_url=seed_url,
        active_spec_version=source.active_spec_version,
        extractor_kind=extractor_kind,
        fetch_tier=fetch_tier,
        graduation_state=source.graduation_state,
        health_state=source.health_state,
        is_stale=source.is_stale,
        baseline_established=source.baseline_established,
        consecutive_suspect_runs=source.consecutive_suspect_runs,
        active_record_count=active_count,
        probation_verified_runs=source.probation_verified_runs,
        probation_required_runs=source.probation_required_runs,
        latest_explore_state=latest_explore.state if latest_explore is not None else None,
        last_run_at=source.last_run_at,
        last_healthy_at=source.last_healthy_at,
        last_run_status=latest_run.status if latest_run is not None else None,
        radar_id=source.radar_id,
        schedule_enabled=source.schedule_enabled,
        schedule_interval_s=source.schedule_interval_s,
        notify_on_gone=source.notify_on_gone,
        next_run_at=source.next_run_at,
        consecutive_fetch_errors=source.consecutive_fetch_errors,
        record_schema=active_spec.record_schema if active_spec is not None else None,
        record_key=list(active_spec.record_key) if active_spec is not None else [],
        schema_locked=source.schema_locked,
        last_error_message=latest_run.error_message if latest_run is not None else None,
        latest_run_summary=latest_run_summary,
        latest_probation_failure=latest_probation_failure,
        repair_attempts_for_incident=source.repair_attempts_for_incident,
        latest_repair_attempt=latest_repair_attempt,
    )


def create_sources_router() -> APIRouter:
    """Create the FastAPI router exposing the 5 source inspection and run trigger routes."""
    router = APIRouter(tags=["sources"])

    @router.get("/api/sources", response_model=list[SourceSummaryDTO])
    async def list_sources(request: Request) -> list[SourceSummaryDTO]:
        db = _require_db(request)

        def _load_sources(conn: sqlite3.Connection) -> list[SourceSummaryDTO]:
            sources = SourceRepository.list_all(conn)
            active_counts = SourceRepository.get_active_record_counts(conn)
            return [
                build_source_summary_dto(
                    conn,
                    source,
                    active_record_count=active_counts.get(source.source_id, 0),
                )
                for source in sources
            ]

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
            if source is None:
                return None
            return build_source_detail_dto(conn, source)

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
            409: {
                "description": (
                    "Source is in 'exploring' state or a run is already in progress "
                    "for this source."
                )
            },
            503: {
                "description": (
                    "Sandbox runner is misconfigured or unavailable for this extractor."
                )
            },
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
        except (
            SourceNotReadyError,
            RunAlreadyInProgressError,
            SourceRepairInProgressError,
        ) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except SandboxConfigurationError as exc:
            detail = str(exc).strip() or "Sandbox runner is not configured for this extractor"
            raise HTTPException(status_code=503, detail=detail) from exc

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

    @router.post(
        "/api/sources/{source_id}/rebaseline",
        response_model=SourceRebaselineResponse,
        responses={
            404: {"description": "Source or active SourceSpec not found."},
            409: {
                "description": (
                    "Source is in 'exploring' state, has no active SourceSpec, is undergoing "
                    "repair, or already has an active run/rebaseline in progress."
                )
            },
            422: {
                "description": (
                    "Confirmation missing/false, or live rebaseline extraction failed "
                    "schema, min_records, or min_fill_rate validation."
                )
            },
            502: {"description": "Live fetch failed during manual rebaseline."},
            503: {
                "description": (
                    "Sandbox runner is misconfigured or unavailable for this extractor."
                )
            },
        },
    )
    async def rebaseline_source(
        source_id: str,
        body: SourceRebaselineRequest,
        request: Request,
    ) -> SourceRebaselineResponse:
        _ = body
        db = _require_db(request)
        orchestrator = _require_orchestrator(request)

        try:
            rebaseline_result = await orchestrator.rebaseline_source(source_id)
        except SourceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (
            SourceNotReadyError,
            RunAlreadyInProgressError,
            SourceRepairInProgressError,
            RebaselineConflictError,
        ) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except RebaselineValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RebaselineFetchError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except (SandboxConfigurationError, RebaselineSandboxUnavailableError) as exc:
            detail = str(exc).strip() or "Sandbox runner is not configured or unavailable"
            raise HTTPException(status_code=503, detail=detail) from exc

        def _load_detail(conn: sqlite3.Connection) -> SourceDetailDTO | None:
            latest = SourceRepository.get(conn, rebaseline_result.source.source_id)
            source_row = latest if latest is not None else rebaseline_result.source
            return build_source_detail_dto(conn, source_row)

        source_detail = await db.run(_load_detail)
        if source_detail is None:
            raise HTTPException(status_code=404, detail=f"Source not found: {source_id!r}")

        return SourceRebaselineResponse(
            source=source_detail,
            run_id=rebaseline_result.run_id,
            archived_count=rebaseline_result.archived_count,
            new_baseline_count=rebaseline_result.new_baseline_count,
        )

    @router.post(
        "/api/sources/{source_id}/repair",
        status_code=202,
        response_model=SourceRepairStartResponse,
        responses={
            400: {"description": "Builtin extractors cannot be automatically repaired."},
            404: {"description": "Source or active SourceSpec not found."},
            409: {
                "description": (
                    "Source is healthy, exploring, already repairing, busy, missing a snapshot, "
                    "or has exhausted its daily repair limit."
                )
            },
            503: {"description": "Automatic repair is unavailable because no LLM is configured."},
        },
    )
    async def trigger_source_repair(
        source_id: str,
        body: SourceRepairTriggerRequest,
        request: Request,
    ) -> SourceRepairStartResponse:
        _ = body
        orchestrator = _require_orchestrator(request)

        try:
            started = await orchestrator.trigger_manual_repair(source_id)
        except SourceNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RepairBuiltinUnsupportedError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (
            RunAlreadyInProgressError,
            SourceRepairInProgressError,
            RepairConflictError,
        ) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except RepairNotConfiguredError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        return SourceRepairStartResponse(
            source_id=started.source_id,
            health_state=started.health_state,
            from_spec_version=started.from_spec_version,
            broken_bundle_id=started.broken_bundle_id,
            repair_attempts_today=started.repair_attempts_today,
            max_daily_repair_attempts=started.max_daily_repair_attempts,
            queued_at=started.queued_at,
        )

    @router.patch(
        "/api/sources/{source_id}/schedule",
        response_model=SourceDetailDTO,
        responses={
            404: {"description": "Source or target Radar not found."},
            409: {
                "description": (
                    "Cannot change Radar membership while the source's current or target "
                    "Radar has an active batch run."
                )
            },
        },
    )
    async def update_source_schedule(
        source_id: str,
        body: SourceScheduleUpdateRequest,
        request: Request,
    ) -> SourceDetailDTO:
        db = _require_db(request)
        batch_service: RadarBatchService | None = getattr(
            request.app.state, "radar_batch_service", None
        )
        active_radar_ids = (
            batch_service.active_radar_ids if batch_service is not None else frozenset()
        )
        radar_id_provided = "radar_id" in body.model_fields_set
        now = datetime.now(UTC)

        def _update_tx(conn: sqlite3.Connection) -> SourceDetailDTO:
            existing = SourceRepository.get(conn, source_id)
            if existing is None:
                raise _RouteNotFoundError(f"Source not found: {source_id!r}")

            if radar_id_provided and body.radar_id != existing.radar_id:
                if body.radar_id is not None and RadarRepository.get(conn, body.radar_id) is None:
                    raise _RouteNotFoundError(f"Radar not found: {body.radar_id!r}")
                if existing.radar_id is not None and existing.radar_id in active_radar_ids:
                    raise _RouteConflictError(
                        f"Cannot detach source {source_id!r} while Radar "
                        f"{existing.radar_id!r} has an active batch run"
                    )
                if body.radar_id is not None and body.radar_id in active_radar_ids:
                    raise _RouteConflictError(
                        f"Cannot attach source {source_id!r} while Radar "
                        f"{body.radar_id!r} has an active batch run"
                    )

            if radar_id_provided:
                updated = SourceRepository.update_schedule(
                    conn,
                    source_id,
                    schedule_enabled=body.schedule_enabled,
                    schedule_interval_s=body.schedule_interval_s,
                    notify_on_gone=body.notify_on_gone,
                    radar_id=body.radar_id,
                    now=now,
                )
            else:
                updated = SourceRepository.update_schedule(
                    conn,
                    source_id,
                    schedule_enabled=body.schedule_enabled,
                    schedule_interval_s=body.schedule_interval_s,
                    notify_on_gone=body.notify_on_gone,
                    now=now,
                )
            if updated is None:
                raise _RouteNotFoundError(f"Source not found: {source_id!r}")
            detail = build_source_detail_dto(conn, updated)
            if detail is None:
                raise _RouteNotFoundError(f"Active SourceSpec not found for source: {source_id!r}")
            return detail

        try:
            return await db.run(_update_tx)
        except _RouteNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except _RouteConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    return router


__all__ = [
    "DEFAULT_PAGE_LIMIT",
    "MAX_PAGE_LIMIT",
    "build_explore_session_dto",
    "build_probation_verification_dto",
    "build_source_detail_dto",
    "build_source_summary_dto",
    "create_sources_router",
]
