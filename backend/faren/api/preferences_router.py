"""M7 REST routes for deterministic $0 Preference Rules and feedback distillation."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, HTTPException, Query, Request

from faren.api.dto import (
    PreferenceDistillRequest,
    PreferenceDistillResponse,
    PreferenceRuleCreateRequest,
    PreferenceRuleDeleteResponse,
    PreferenceRuleDTO,
    PreferenceRuleListResponse,
    PreferenceRuleUpdateRequest,
)
from faren.notify.preferences import (
    _UNSET,
    PreferenceRuleConflictError,
    PreferenceRuleNotFoundError,
    PreferenceRuleScopeNotFoundError,
    PreferenceRuleService,
    PreferenceRuleValidationError,
)
from faren.storage.repositories import PreferenceRuleKind, PreferenceRuleRow


def _get_preference_service(request: Request) -> PreferenceRuleService:
    svc: PreferenceRuleService | None = getattr(request.app.state, "preference_rule_service", None)
    if svc is None:
        raise HTTPException(status_code=503, detail="Preference rule service is not initialized")
    return svc


def _row_to_dto(row: PreferenceRuleRow) -> PreferenceRuleDTO:
    return PreferenceRuleDTO(
        rule_id=row.rule_id,
        scope_radar_id=row.scope_radar_id,
        source_id=row.source_id,
        kind=row.kind,
        pattern=row.pattern,
        field_name=row.field_name,
        weight=row.weight,
        enabled=row.enabled,
        origin=row.origin,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def create_preferences_router() -> APIRouter:
    router = APIRouter(prefix="/api/preference-rules", tags=["preferences"])

    @router.get("", response_model=PreferenceRuleListResponse)
    async def list_preference_rules(
        request: Request,
        scope_radar_id: Annotated[str | None, Query()] = None,
        source_id: Annotated[str | None, Query()] = None,
        kind: Annotated[PreferenceRuleKind | None, Query()] = None,
        enabled: Annotated[bool | None, Query()] = None,
    ) -> PreferenceRuleListResponse:
        svc = _get_preference_service(request)
        rows = await svc.list_rules(
            scope_radar_id=scope_radar_id,
            source_id=source_id,
            kind=kind,
            enabled=enabled,
        )
        return PreferenceRuleListResponse(items=[_row_to_dto(r) for r in rows])

    @router.post("", response_model=PreferenceRuleDTO, status_code=201)
    async def create_preference_rule(
        request: Request,
        payload: PreferenceRuleCreateRequest,
    ) -> PreferenceRuleDTO:
        svc = _get_preference_service(request)
        try:
            row = await svc.create_rule(
                kind=payload.kind,
                pattern=payload.pattern,
                field_name=payload.field_name,
                weight=payload.weight,
                scope_radar_id=payload.scope_radar_id,
                source_id=payload.source_id,
                enabled=payload.enabled,
                origin="user",
            )
        except PreferenceRuleScopeNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PreferenceRuleConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except PreferenceRuleValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _row_to_dto(row)

    @router.post("/distill", response_model=PreferenceDistillResponse)
    async def distill_preference_rules(
        request: Request,
        payload: Annotated[PreferenceDistillRequest | None, Body()] = None,
    ) -> PreferenceDistillResponse:
        svc = _get_preference_service(request)
        effective = payload if payload is not None else PreferenceDistillRequest()
        try:
            result = await svc.distill_from_feedback(
                scope_radar_id=effective.scope_radar_id,
                source_id=effective.source_id,
                min_occurrences=effective.min_occurrences,
                use_llm=effective.use_llm,
            )
        except PreferenceRuleScopeNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PreferenceRuleConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except PreferenceRuleValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return PreferenceDistillResponse(
            created=[_row_to_dto(r) for r in result.created],
            skipped_existing=result.skipped_existing,
            analyzed_feedback_count=result.analyzed_feedback_count,
            mode=result.mode,
        )

    @router.put("/{rule_id}", response_model=PreferenceRuleDTO)
    async def update_preference_rule(
        rule_id: str,
        request: Request,
        payload: PreferenceRuleUpdateRequest,
    ) -> PreferenceRuleDTO:
        svc = _get_preference_service(request)
        fields = payload.model_fields_set
        try:
            row = await svc.update_rule(
                rule_id,
                kind=payload.kind if "kind" in fields else _UNSET,
                pattern=payload.pattern if "pattern" in fields else _UNSET,
                field_name=payload.field_name if "field_name" in fields else _UNSET,
                weight=payload.weight if "weight" in fields else _UNSET,
                scope_radar_id=payload.scope_radar_id if "scope_radar_id" in fields else _UNSET,
                source_id=payload.source_id if "source_id" in fields else _UNSET,
                enabled=payload.enabled if "enabled" in fields else _UNSET,
            )
        except (PreferenceRuleNotFoundError, PreferenceRuleScopeNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PreferenceRuleValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _row_to_dto(row)

    @router.delete("/{rule_id}", response_model=PreferenceRuleDeleteResponse)
    async def delete_preference_rule(
        rule_id: str,
        request: Request,
    ) -> PreferenceRuleDeleteResponse:
        svc = _get_preference_service(request)
        deleted = await svc.delete_rule(rule_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Preference rule not found: {rule_id}")
        return PreferenceRuleDeleteResponse(deleted=True, rule_id=rule_id)

    return router


__all__ = ["create_preferences_router"]
