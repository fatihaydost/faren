"""REST router for M5 Agent X-Ray timeline, SourceSpec history/edit/rollback, and snapshots."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime

from fastapi import APIRouter, Header, HTTPException, Query, Request

from faren.agent.dom_inspector import is_pdf_document
from faren.agent.health_canary import HEALTH_CANARY_MAX_LLM_CALLS_PER_DAY
from faren.agent.repairer import MAX_DAILY_REPAIR_ATTEMPTS
from faren.api.dto import (
    DailyTokenUsagePointDTO,
    DryRunResultDTO,
    ManualSpecEditPayloadDTO,
    ManualSpecEditResponse,
    RunEventDTO,
    SnapshotBundleSummaryDTO,
    SnapshotDocMetaDTO,
    SnapshotPreviewResponse,
    SnapshotsListResponse,
    SourceDetailDTO,
    SourceSpecDetailDTO,
    SourceSpecDiffResponse,
    SourceSpecListResponse,
    SourceSpecVersionSummaryDTO,
    SourceUsageSummaryDTO,
    SourceXRayResponse,
    SpecRollbackRequest,
    SpecRollbackResponse,
)
from faren.api.sources_router import build_source_detail_dto
from faren.fetch.snapshot_store import SnapshotStore
from faren.llm.redaction import SecretRedactionRegistry, redact_secrets
from faren.records.models import schemas_match_for_lock
from faren.sources.models import SnapshotBundle
from faren.sources.spec_manager import (
    DryRunOutcome,
    ManualSpecEditRequest,
    SpecConflictError,
    SpecManager,
    SpecNotFoundError,
    SpecSandboxUnavailableError,
    SpecValidationError,
    get_source_usage_7d,
)
from faren.storage.db import Database
from faren.storage.repositories import (
    HealthCanaryCheckRepository,
    InvalidCursorError,
    RepairAttemptRepository,
    RunEventRepository,
    SnapshotRepository,
    SourceRepository,
    SourceSpecRepository,
)


def _require_db(request: Request) -> Database:
    db: Database | None = getattr(request.app.state, "db", None)
    if db is None:
        raise HTTPException(status_code=503, detail="Database is not initialized")
    return db


def _require_spec_manager(request: Request) -> SpecManager:
    manager: SpecManager | None = getattr(request.app.state, "spec_manager", None)
    if manager is None:
        raise HTTPException(status_code=503, detail="SpecManager is not initialized")
    return manager


def _dry_run_to_dto(outcome: DryRunOutcome) -> DryRunResultDTO:
    return DryRunResultDTO(
        ok=outcome.ok,
        bundle_id=outcome.bundle_id,
        records_extracted=outcome.records_extracted,
        preview_records=list(outcome.preview_records),
        validation_errors=list(outcome.validation_errors),
        stderr_tail=outcome.stderr_tail,
        duration_ms=outcome.duration_ms,
    )


def _format_validation_error(exc: SpecValidationError) -> str:
    if exc.errors:
        return "; ".join(exc.errors)
    return str(exc)


def _compute_bundle_size_bytes(
    snapshot_store: SnapshotStore | None,
    bundle: SnapshotBundle,
) -> int:
    if snapshot_store is None:
        return 0
    total = 0
    try:
        with snapshot_store.pin_bundle(bundle.bundle_id):
            reader = snapshot_store.open_reader(bundle)
            for doc in bundle.documents:
                try:
                    total += len(reader.read_bytes(doc))
                except Exception:
                    continue
                for xhr in doc.captured_xhr:
                    try:
                        total += len(reader.read_bytes(xhr))
                    except Exception:
                        continue
    except Exception:
        return 0
    return total


def create_xray_router() -> APIRouter:
    """Create the M5 Agent X-Ray, SourceSpec history/manual-edit/rollback, and Snapshot router."""
    router = APIRouter(prefix="/api/sources", tags=["xray"])

    # ------------------------------------------------------------------
    # Agent X-Ray Timeline, Budgets & 7-Day Token Strip (S5 / C6)
    # ------------------------------------------------------------------

    @router.get("/{source_id}/xray", response_model=SourceXRayResponse)
    async def get_source_xray(
        source_id: str,
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
        after_event_id: str | None = Query(default=None),
        event_type: str | None = Query(default=None),
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    ) -> SourceXRayResponse:
        db = _require_db(request)
        effective_after = after_event_id
        if effective_after is None and cursor is None and last_event_id:
            stripped_header = last_event_id.strip()
            if stripped_header:
                effective_after = stripped_header

        def _tx(conn: sqlite3.Connection) -> SourceXRayResponse:
            source = SourceRepository.get(conn, source_id)
            if source is None:
                raise SpecNotFoundError(f"Source not found: {source_id!r}")

            now = datetime.now(UTC)
            utc_day = now.strftime("%Y-%m-%d")
            canary_calls_today = HealthCanaryCheckRepository.count_llm_calls_for_day(
                conn,
                source_id=source_id,
                day_utc=utc_day,
            )
            repair_attempts_today = RepairAttemptRepository.count_for_day(
                conn,
                source_id=source_id,
                day_utc=utc_day,
            )
            usage = get_source_usage_7d(conn, source_id, now=now)
            event_page = RunEventRepository.list_for_source(
                conn,
                source_id,
                limit=limit,
                cursor=cursor,
                after_event_id=effective_after,
                event_type=event_type,
            )
            return SourceXRayResponse(
                source_id=source.source_id,
                active_spec_version=source.active_spec_version,
                graduation_state=source.graduation_state,
                health_state=source.health_state,
                probation_verified_runs=source.probation_verified_runs,
                probation_required_runs=source.probation_required_runs,
                health_canary_calls_today=canary_calls_today,
                max_daily_health_canary_calls=HEALTH_CANARY_MAX_LLM_CALLS_PER_DAY,
                repair_attempts_today=repair_attempts_today,
                max_daily_repair_attempts=MAX_DAILY_REPAIR_ATTEMPTS,
                usage_7d=SourceUsageSummaryDTO(
                    days=[
                        DailyTokenUsagePointDTO(
                            day_utc=pt.day_utc,
                            tokens=pt.tokens,
                            llm_calls=pt.llm_calls,
                        )
                        for pt in usage.days
                    ],
                    total_tokens_7d=usage.total_tokens_7d,
                    total_llm_calls_7d=usage.total_llm_calls_7d,
                    zero_llm_runs_7d=usage.zero_llm_runs_7d,
                    llm_runs_7d=usage.llm_runs_7d,
                ),
                events=[
                    RunEventDTO(
                        event_id=ev.event_id,
                        source_id=ev.source_id,
                        radar_id=ev.radar_id,
                        run_id=ev.run_id,
                        event_type=ev.event_type,
                        payload=dict(ev.payload),
                        created_at=ev.created_at,
                    )
                    for ev in event_page.items
                ],
                next_cursor=event_page.next_cursor,
            )

        try:
            return await db.run(_tx)
        except SpecNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (InvalidCursorError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # SourceSpec History, Diff, Manual Edit & One-Click Rollback (S4 / C5)
    # ------------------------------------------------------------------

    @router.get("/{source_id}/specs", response_model=SourceSpecListResponse)
    async def list_source_specs(
        source_id: str,
        request: Request,
    ) -> SourceSpecListResponse:
        db = _require_db(request)

        def _tx(conn: sqlite3.Connection) -> SourceSpecListResponse:
            source = SourceRepository.get(conn, source_id)
            if source is None:
                raise SpecNotFoundError(f"Source not found: {source_id!r}")
            spec_rows = SourceSpecRepository.list_for_source(conn, source_id)
            active_spec = (
                SourceSpecRepository.get(conn, source_id, source.active_spec_version)
                if source.active_spec_version is not None
                else None
            )
            items: list[SourceSpecVersionSummaryDTO] = []
            for row in reversed(spec_rows):
                compatible = True
                if source.schema_locked and active_spec is not None:
                    compatible = schemas_match_for_lock(
                        active_spec.record_schema,
                        row.spec.record_schema,
                        active_spec.record_key,
                        row.spec.record_key,
                    )
                items.append(
                    SourceSpecVersionSummaryDTO(
                        version=row.version,
                        is_active=(row.version == source.active_spec_version),
                        author=row.spec.author,
                        summary=row.spec.summary,
                        fetch_tier=row.spec.fetch_plan.tier,
                        extractor_kind=row.spec.extractor.kind,
                        schema_compatible_with_active=compatible,
                        created_at=row.created_at,
                    )
                )
            return SourceSpecListResponse(
                source_id=source.source_id,
                active_spec_version=source.active_spec_version,
                schema_locked=source.schema_locked,
                items=items,
            )

        try:
            return await db.run(_tx)
        except SpecNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.get("/{source_id}/specs/diff", response_model=SourceSpecDiffResponse)
    async def diff_source_specs(
        source_id: str,
        request: Request,
        from_version: int = Query(..., ge=1),
        to_version: int = Query(..., ge=1),
    ) -> SourceSpecDiffResponse:
        manager = _require_spec_manager(request)
        try:
            diff = await manager.diff_specs(
                source_id,
                from_version=from_version,
                to_version=to_version,
            )
        except SpecNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SpecValidationError as exc:
            raise HTTPException(status_code=422, detail=_format_validation_error(exc)) from exc
        return SourceSpecDiffResponse(
            source_id=diff.source_id,
            from_version=diff.from_version,
            to_version=diff.to_version,
            extractor_unified_diff=diff.extractor_unified_diff,
            fetch_plan_changed=diff.fetch_plan_changed,
            fetch_plan_diff=dict(diff.fetch_plan_diff),
            expectations_changed=diff.expectations_changed,
            expectations_diff=dict(diff.expectations_diff),
            schema_changed=diff.schema_changed,
            learnings_changed=diff.learnings_changed,
        )

    @router.post("/{source_id}/specs/manual", response_model=ManualSpecEditResponse)
    async def manual_edit_source_spec(
        source_id: str,
        payload: ManualSpecEditPayloadDTO,
        request: Request,
    ) -> ManualSpecEditResponse:
        manager = _require_spec_manager(request)
        db = _require_db(request)
        edit_req = ManualSpecEditRequest(
            fetch_plan=payload.fetch_plan,
            expectations=payload.expectations,
            extractor=payload.extractor,
            record_schema=payload.record_schema,
            record_key=payload.record_key,
            learnings=payload.learnings,
            summary=payload.summary,
            dry_run=payload.dry_run,
            snapshot_bundle_id=payload.snapshot_bundle_id,
        )
        try:
            if payload.dry_run:
                dry_run = await manager.dry_run_manual_spec(source_id, edit_req)
                return ManualSpecEditResponse(
                    dry_run_only=True,
                    dry_run=_dry_run_to_dto(dry_run),
                    source=None,
                    spec=None,
                )
            mutation = await manager.save_manual_spec(source_id, edit_req)
        except SpecNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SpecConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except SpecValidationError as exc:
            raise HTTPException(status_code=422, detail=_format_validation_error(exc)) from exc
        except SpecSandboxUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        detail: SourceDetailDTO | None = await db.run(
            lambda conn: build_source_detail_dto(conn, mutation.source)
        )
        return ManualSpecEditResponse(
            dry_run_only=False,
            dry_run=_dry_run_to_dto(mutation.dry_run) if mutation.dry_run is not None else None,
            source=detail,
            spec=SourceSpecDetailDTO(
                source_id=mutation.spec_row.source_id,
                version=mutation.spec_row.version,
                is_active=(mutation.spec_row.version == mutation.source.active_spec_version),
                created_at=mutation.spec_row.created_at,
                spec=mutation.spec_row.spec,
            ),
        )

    @router.post("/{source_id}/specs/rollback", response_model=SpecRollbackResponse)
    async def rollback_source_spec(
        source_id: str,
        payload: SpecRollbackRequest,
        request: Request,
    ) -> SpecRollbackResponse:
        manager = _require_spec_manager(request)
        db = _require_db(request)
        try:
            mutation = await manager.rollback_spec(
                source_id,
                target_version=payload.target_version,
                summary=payload.summary,
            )
        except SpecNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SpecConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except SpecValidationError as exc:
            raise HTTPException(status_code=422, detail=_format_validation_error(exc)) from exc

        detail = await db.run(lambda conn: build_source_detail_dto(conn, mutation.source))
        if detail is None:
            raise HTTPException(
                status_code=404,
                detail=f"Source detail unavailable for {source_id!r}",
            )
        return SpecRollbackResponse(
            source=detail,
            spec=SourceSpecDetailDTO(
                source_id=mutation.spec_row.source_id,
                version=mutation.spec_row.version,
                is_active=(mutation.spec_row.version == mutation.source.active_spec_version),
                created_at=mutation.spec_row.created_at,
                spec=mutation.spec_row.spec,
            ),
            rolled_back_to_version=payload.target_version,
        )

    @router.get("/{source_id}/specs/{version}", response_model=SourceSpecDetailDTO)
    async def get_source_spec_detail(
        source_id: str,
        version: int,
        request: Request,
    ) -> SourceSpecDetailDTO:
        if version < 1:
            raise HTTPException(status_code=422, detail="Spec version must be >= 1")
        manager = _require_spec_manager(request)
        db = _require_db(request)
        try:
            row = await manager.get_spec(source_id, version)
        except SpecNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        source = await db.run(lambda conn: SourceRepository.get(conn, source_id))
        return SourceSpecDetailDTO(
            source_id=row.source_id,
            version=row.version,
            is_active=(source is not None and source.active_spec_version == row.version),
            created_at=row.created_at,
            spec=row.spec,
        )

    # ------------------------------------------------------------------
    # Bounded Safe Snapshot Inspector (S5 / m5)
    # ------------------------------------------------------------------

    @router.get("/{source_id}/snapshots", response_model=SnapshotsListResponse)
    async def list_source_snapshots(
        source_id: str,
        request: Request,
        limit: int = Query(default=25, ge=1, le=100),
    ) -> SnapshotsListResponse:
        db = _require_db(request)
        snapshot_store: SnapshotStore | None = getattr(request.app.state, "snapshot_store", None)

        def _tx(
            conn: sqlite3.Connection,
        ) -> tuple[str | None, list[tuple[str, SnapshotBundle, bool]]]:
            source = SourceRepository.get(conn, source_id)
            if source is None:
                raise SpecNotFoundError(f"Source not found: {source_id!r}")
            rows = SnapshotRepository.list_for_source(conn, source_id)[:limit]
            return (
                source.last_healthy_bundle_id,
                [(snap.bundle_id, snap.bundle, snap.pinned) for snap in rows],
            )

        try:
            last_healthy_id, raw_items = await db.run(_tx)
        except SpecNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        def _build_items() -> list[SnapshotBundleSummaryDTO]:
            reg: SecretRedactionRegistry | None = getattr(
                request.app.state, "redaction_registry", None
            )
            active_secrets: tuple[str, ...] = reg.snapshot() if reg is not None else ()
            items: list[SnapshotBundleSummaryDTO] = []
            for bundle_id, bundle, pinned in raw_items:
                docs_meta: list[SnapshotDocMetaDTO] = []
                for idx, doc in enumerate(bundle.documents):
                    docs_meta.append(
                        SnapshotDocMetaDTO(
                            doc_index=idx,
                            url=redact_secrets(doc.url, active_secrets),
                            content_type=doc.content_type,
                            status_code=doc.status_code,
                            is_pdf=is_pdf_document(doc),
                            xhr_count=len(doc.captured_xhr),
                            xhr_urls=[
                                redact_secrets(xhr.url, active_secrets) for xhr in doc.captured_xhr
                            ],
                        )
                    )
                items.append(
                    SnapshotBundleSummaryDTO(
                        bundle_id=bundle_id,
                        source_id=bundle.source_id,
                        fetched_at=bundle.fetched_at,
                        document_count=len(bundle.documents),
                        size_bytes=_compute_bundle_size_bytes(snapshot_store, bundle),
                        pinned=pinned,
                        is_last_healthy=(bundle_id == last_healthy_id),
                        documents=docs_meta,
                    )
                )
            return items

        items = await asyncio.to_thread(_build_items)
        return SnapshotsListResponse(source_id=source_id, items=items)

    @router.get(
        "/{source_id}/snapshots/{bundle_id}/preview",
        response_model=SnapshotPreviewResponse,
    )
    async def preview_source_snapshot(
        source_id: str,
        bundle_id: str,
        request: Request,
        doc_index: int = Query(default=0, ge=0),
        xhr_index: int | None = Query(default=None, ge=0),
    ) -> SnapshotPreviewResponse:
        manager = _require_spec_manager(request)
        try:
            preview = await manager.preview_snapshot(
                source_id,
                bundle_id,
                doc_index=doc_index,
                xhr_index=xhr_index,
            )
        except SpecNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SpecValidationError as exc:
            raise HTTPException(status_code=422, detail=_format_validation_error(exc)) from exc
        return SnapshotPreviewResponse(
            bundle_id=preview.bundle_id,
            source_id=preview.source_id,
            doc_index=preview.doc_index,
            xhr_index=preview.xhr_index,
            url=preview.url,
            content_type=preview.content_type,
            size_bytes=preview.size_bytes,
            is_pdf=preview.is_pdf,
            truncated=preview.truncated,
            preview_text=preview.preview_text,
        )

    return router


__all__ = ["create_xray_router"]
