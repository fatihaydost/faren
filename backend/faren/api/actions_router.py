"""FastAPI router for M6b Non-Blocking HITL Action Approval Queue (``/api/actions``)."""

from __future__ import annotations

from typing import Annotated, NoReturn

from fastapi import APIRouter, HTTPException, Query, Request

from faren.actions.queue import (
    ActionConflictError,
    ActionForbiddenError,
    ActionNotFoundError,
    ActionQueueService,
    ActionValidationError,
)
from faren.api.dto import (
    ActionApproveRequest,
    ActionRejectRequest,
    PendingActionDTO,
    PendingActionsListResponse,
)
from faren.storage.repositories import PendingActionRow, PendingActionStatus


def _require_action_queue(request: Request) -> ActionQueueService:
    service = getattr(request.app.state, "action_queue_service", None)
    if not isinstance(service, ActionQueueService):
        raise HTTPException(status_code=503, detail="ActionQueueService is not initialized")
    return service


def _row_to_dto(row: PendingActionRow) -> PendingActionDTO:
    return PendingActionDTO(
        action_id=row.action_id,
        radar_id=row.radar_id,
        source_id=row.source_id,
        brief_id=row.brief_id,
        server_id=row.server_id,
        server_name_snapshot=row.server_name_snapshot,
        tool_name=row.tool_name,
        title=row.title,
        rationale=row.rationale,
        proposed_args_json=row.proposed_args_json,
        executed_args_json=row.executed_args_json,
        status=row.status,
        tool_call_id=row.tool_call_id,
        result_preview=row.result_preview,
        error_message=row.error_message,
        decision_note=row.decision_note,
        expires_at=row.expires_at,
        created_at=row.created_at,
        decided_at=row.decided_at,
        executed_at=row.executed_at,
    )


def _raise_http_for_action_error(exc: Exception) -> NoReturn:
    if isinstance(exc, ActionNotFoundError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, ActionForbiddenError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, ActionConflictError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, ActionValidationError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    raise exc


def create_actions_router() -> APIRouter:
    """Create the ``/api/actions`` router."""
    router = APIRouter(prefix="/api/actions", tags=["actions"])

    @router.get("", response_model=PendingActionsListResponse)
    async def list_actions(
        request: Request,
        status: Annotated[PendingActionStatus | None, Query()] = None,
        radar_id: Annotated[str | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> PendingActionsListResponse:
        queue = _require_action_queue(request)
        try:
            items, pending_count = await queue.list_actions(
                status=status,
                radar_id=radar_id,
                limit=limit,
            )
        except Exception as exc:
            _raise_http_for_action_error(exc)
        return PendingActionsListResponse(
            items=[_row_to_dto(item) for item in items],
            pending_count=pending_count,
        )

    @router.get("/{action_id}", response_model=PendingActionDTO)
    async def get_action(action_id: str, request: Request) -> PendingActionDTO:
        queue = _require_action_queue(request)
        try:
            item = await queue.get_action(action_id)
        except Exception as exc:
            _raise_http_for_action_error(exc)
        return _row_to_dto(item)

    @router.post("/{action_id}/approve", response_model=PendingActionDTO)
    async def approve_action(
        action_id: str,
        payload: ActionApproveRequest,
        request: Request,
    ) -> PendingActionDTO:
        queue = _require_action_queue(request)
        try:
            settled = await queue.approve_action(
                action_id,
                arguments=payload.arguments,
                decision_note=payload.decision_note,
            )
        except Exception as exc:
            _raise_http_for_action_error(exc)
        return _row_to_dto(settled)

    @router.post("/{action_id}/reject", response_model=PendingActionDTO)
    async def reject_action(
        action_id: str,
        payload: ActionRejectRequest,
        request: Request,
    ) -> PendingActionDTO:
        queue = _require_action_queue(request)
        try:
            rejected = await queue.reject_action(
                action_id,
                decision_note=payload.decision_note,
            )
        except Exception as exc:
            _raise_http_for_action_error(exc)
        return _row_to_dto(rejected)

    return router


__all__ = ["create_actions_router"]
