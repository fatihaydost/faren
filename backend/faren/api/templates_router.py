"""M7 REST routes for the Horizontal 4-Domain Starter Template Gallery (P4, C4)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, HTTPException, Request

from faren.api.dto import (
    SkillDTO,
    TemplateCardDTO,
    TemplateInstallSkillRequest,
    TemplateListResponse,
)
from faren.llm.redaction import SecretRedactionRegistry
from faren.skills.service import SkillConflictError, SkillRadarNotFoundError
from faren.skills.templates import (
    TemplateNotFoundError,
    install_template_skill,
    list_starter_templates_with_install_state,
)
from faren.storage.db import Database


def _get_db(request: Request) -> Database:
    db: Database | None = getattr(request.app.state, "db", None)
    if db is None:
        raise HTTPException(status_code=503, detail="Database is not initialized")
    return db


def create_templates_router() -> APIRouter:
    router = APIRouter(prefix="/api/templates", tags=["templates"])

    @router.get("", response_model=TemplateListResponse)
    async def list_templates(request: Request) -> TemplateListResponse:
        db = _get_db(request)
        pairs = await list_starter_templates_with_install_state(db)
        return TemplateListResponse(
            items=[
                TemplateCardDTO(
                    template_id=tmpl.template_id,
                    category=tmpl.category,
                    title_tr=tmpl.title_tr,
                    title_en=tmpl.title_en,
                    summary_tr=tmpl.summary_tr,
                    summary_en=tmpl.summary_en,
                    goal_tr=tmpl.goal_tr,
                    goal_en=tmpl.goal_en,
                    recommended_fetch_tier=tmpl.recommended_fetch_tier,
                    recommended_interval_s=tmpl.recommended_interval_s,
                    starter_skill_slug=tmpl.starter_skill_slug,
                    starter_skill_installed=installed,
                )
                for tmpl, installed in pairs
            ]
        )

    @router.post("/{template_id}/install-skill", response_model=SkillDTO, status_code=201)
    async def install_starter_skill(
        template_id: str,
        request: Request,
        payload: Annotated[TemplateInstallSkillRequest | None, Body()] = None,
    ) -> SkillDTO:
        db = _get_db(request)
        effective = payload if payload is not None else TemplateInstallSkillRequest()
        registry: SecretRedactionRegistry | None = getattr(
            request.app.state, "redaction_registry", None
        )
        try:
            record = await install_template_skill(
                db,
                template_id=template_id,
                scope_radar_id=effective.scope_radar_id,
                secrets_provider=registry.snapshot if registry is not None else None,
            )
        except (TemplateNotFoundError, SkillRadarNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SkillConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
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

    return router


__all__ = ["create_templates_router"]
