"""M7 REST routes for opt-in Telegram push alert settings, testing, and callback polling."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, HTTPException, Request

from faren.api.dto import (
    TelegramPollCallbacksRequest,
    TelegramPollCallbacksResponse,
    TelegramSettingsUpdateRequest,
    TelegramStatusDTO,
    TelegramTestRequest,
    TelegramTestResponse,
)
from faren.notify.telegram import (
    TelegramDeliveryError,
    TelegramNotConfiguredError,
    TelegramService,
    TelegramStatus,
)


def _get_telegram_service(request: Request) -> TelegramService:
    svc: TelegramService | None = getattr(request.app.state, "telegram_service", None)
    if svc is None:
        raise HTTPException(status_code=503, detail="Telegram service is not initialized")
    return svc


def _status_to_dto(status: TelegramStatus) -> TelegramStatusDTO:
    return TelegramStatusDTO(
        configured=status.configured,
        enabled=status.enabled,
        masked_chat_id=status.masked_chat_id,
        last_sent_at=status.last_sent_at,
        last_error=status.last_error,
    )


def create_telegram_router() -> APIRouter:
    router = APIRouter(prefix="/api/telegram", tags=["telegram"])

    @router.get("/status", response_model=TelegramStatusDTO)
    async def get_telegram_status(request: Request) -> TelegramStatusDTO:
        svc = _get_telegram_service(request)
        return _status_to_dto(await svc.get_status())

    @router.put("/settings", response_model=TelegramStatusDTO)
    async def update_telegram_settings(
        request: Request,
        payload: TelegramSettingsUpdateRequest,
    ) -> TelegramStatusDTO:
        svc = _get_telegram_service(request)
        try:
            status = await svc.set_enabled(payload.enabled)
        except TelegramNotConfiguredError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _status_to_dto(status)

    @router.post("/test", response_model=TelegramTestResponse)
    async def send_telegram_test(
        request: Request,
        payload: Annotated[TelegramTestRequest | None, Body()] = None,
    ) -> TelegramTestResponse:
        _ = payload
        svc = _get_telegram_service(request)
        try:
            result = await svc.send_test_message()
        except TelegramNotConfiguredError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except TelegramDeliveryError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return TelegramTestResponse(
            ok=result.ok,
            message_id=result.message_id,
            sent_at=result.sent_at,
        )

    @router.post("/poll-callbacks", response_model=TelegramPollCallbacksResponse)
    async def poll_telegram_callbacks(
        request: Request,
        payload: Annotated[TelegramPollCallbacksRequest | None, Body()] = None,
    ) -> TelegramPollCallbacksResponse:
        _ = payload
        svc = _get_telegram_service(request)
        try:
            result = await svc.poll_callbacks()
        except TelegramNotConfiguredError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except TelegramDeliveryError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return TelegramPollCallbacksResponse(
            processed=result.processed,
            ignored=result.ignored,
            updated_feedback_ids=list(result.updated_feedback_ids),
        )

    return router


__all__ = ["create_telegram_router"]
