"""FastAPI router for M6b User-Defined Markdown+YAML Skills (``/api/skills``)."""

from __future__ import annotations

from typing import Annotated, NoReturn

from fastapi import APIRouter, HTTPException, Query, Request

from faren.api.dto import (
    SkillCreateRequest,
    SkillDeleteResponse,
    SkillDTO,
    SkillExportResponse,
    SkillImportRequest,
    SkillsListResponse,
    SkillUpdateRequest,
)
from faren.skills.service import (
    _UNSET,
    SkillConflictError,
    SkillNotFoundError,
    SkillRadarNotFoundError,
    SkillRecord,
    SkillService,
    SkillValidationError,
)


def _require_skill_service(request: Request) -> SkillService:
    service = getattr(request.app.state, "skill_service", None)
    if not isinstance(service, SkillService):
        raise HTTPException(status_code=503, detail="SkillService is not initialized")
    return service


def _record_to_dto(record: SkillRecord) -> SkillDTO:
    return SkillDTO(
        skill_id=record.skill_id,
        slug=record.slug,
        name=record.name,
        description=record.description,
        instructions=record.instructions,
        tags=list(record.tags),
        scope_radar_id=record.scope_radar_id,
        enabled=record.enabled,
        is_builtin=record.is_builtin,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _raise_http_for_skill_error(exc: Exception) -> NoReturn:
    if isinstance(exc, (SkillNotFoundError, SkillRadarNotFoundError)):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, SkillConflictError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, SkillValidationError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    raise exc


def create_skills_router() -> APIRouter:
    """Create the ``/api/skills`` router."""
    router = APIRouter(prefix="/api/skills", tags=["skills"])

    @router.get("", response_model=SkillsListResponse)
    async def list_skills(
        request: Request,
        enabled: Annotated[bool | None, Query()] = None,
        scope_radar_id: Annotated[str | None, Query()] = None,
    ) -> SkillsListResponse:
        service = _require_skill_service(request)
        try:
            items = await service.list_skills(
                enabled=enabled,
                scope_radar_id=scope_radar_id,
            )
        except Exception as exc:
            _raise_http_for_skill_error(exc)
        return SkillsListResponse(items=[_record_to_dto(item) for item in items])

    @router.post("", response_model=SkillDTO, status_code=201)
    async def create_skill(
        payload: SkillCreateRequest,
        request: Request,
    ) -> SkillDTO:
        service = _require_skill_service(request)
        try:
            created = await service.create_skill(
                slug=payload.slug,
                name=payload.name,
                description=payload.description,
                instructions=payload.instructions,
                tags=payload.tags,
                scope_radar_id=payload.scope_radar_id,
                enabled=payload.enabled,
            )
        except Exception as exc:
            _raise_http_for_skill_error(exc)
        return _record_to_dto(created)

    @router.post("/import", response_model=SkillDTO, status_code=201)
    async def import_skill_markdown(
        payload: SkillImportRequest,
        request: Request,
    ) -> SkillDTO:
        service = _require_skill_service(request)
        try:
            imported = await service.import_skill_markdown(
                markdown=payload.markdown,
                scope_radar_id=payload.scope_radar_id,
            )
        except Exception as exc:
            _raise_http_for_skill_error(exc)
        return _record_to_dto(imported)

    @router.get("/{skill_id}", response_model=SkillDTO)
    async def get_skill(skill_id: str, request: Request) -> SkillDTO:
        service = _require_skill_service(request)
        try:
            record = await service.get_skill(skill_id)
        except Exception as exc:
            _raise_http_for_skill_error(exc)
        return _record_to_dto(record)

    @router.put("/{skill_id}", response_model=SkillDTO)
    async def update_skill(
        skill_id: str,
        payload: SkillUpdateRequest,
        request: Request,
    ) -> SkillDTO:
        service = _require_skill_service(request)
        fields = payload.model_fields_set
        try:
            updated = await service.update_skill(
                skill_id,
                slug=payload.slug if "slug" in fields and payload.slug is not None else _UNSET,
                name=payload.name if "name" in fields and payload.name is not None else _UNSET,
                description=(
                    payload.description
                    if "description" in fields and payload.description is not None
                    else _UNSET
                ),
                instructions=(
                    payload.instructions
                    if "instructions" in fields and payload.instructions is not None
                    else _UNSET
                ),
                tags=payload.tags if "tags" in fields and payload.tags is not None else _UNSET,
                scope_radar_id=payload.scope_radar_id if "scope_radar_id" in fields else _UNSET,
                enabled=(
                    payload.enabled
                    if "enabled" in fields and payload.enabled is not None
                    else _UNSET
                ),
            )
        except Exception as exc:
            _raise_http_for_skill_error(exc)
        return _record_to_dto(updated)

    @router.delete("/{skill_id}", response_model=SkillDeleteResponse)
    async def delete_skill(skill_id: str, request: Request) -> SkillDeleteResponse:
        service = _require_skill_service(request)
        try:
            await service.delete_skill(skill_id)
        except Exception as exc:
            _raise_http_for_skill_error(exc)
        return SkillDeleteResponse(deleted=True, skill_id=skill_id)

    @router.get("/{skill_id}/export", response_model=SkillExportResponse)
    async def export_skill_markdown(skill_id: str, request: Request) -> SkillExportResponse:
        service = _require_skill_service(request)
        try:
            record, markdown = await service.export_skill_markdown(skill_id)
        except Exception as exc:
            _raise_http_for_skill_error(exc)
        return SkillExportResponse(
            skill_id=record.skill_id,
            slug=record.slug,
            markdown=markdown,
        )

    return router


__all__ = ["create_skills_router"]
