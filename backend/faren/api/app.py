"""FastAPI application factory for Faren's localhost-only v1 API."""

from __future__ import annotations

import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from pydantic.json_schema import models_json_schema

from faren import __version__
from faren.api.events_models import HeartbeatPayload, SSEEvent
from faren.api.security import (
    DEFAULT_ALLOWED_ORIGIN_PORTS,
    LocalhostGuardMiddleware,
    validate_port_allowlist,
)
from faren.api.sse import EventBus, create_sse_router
from faren.storage.db import Database, resolve_default_db_path


class HealthResponse(BaseModel):
    """Read-only health check payload reporting SQLite WAL mode and schema version."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"]
    version: str
    db_journal_mode: str
    schema_version: str | None


class _FarenFastAPI(FastAPI):
    """FastAPI subclass that registers SSE contract models in OpenAPI components.schemas."""

    def openapi(self) -> dict[str, Any]:
        schema = super().openapi()
        components = schema.setdefault("components", {})
        schemas = components.setdefault("schemas", {})
        if "SSEEvent" not in schemas or "HeartbeatPayload" not in schemas:
            _, defs_container = models_json_schema(
                [
                    (SSEEvent, "serialization"),
                    (HeartbeatPayload, "serialization"),
                ],
                ref_template="#/components/schemas/{model}",
            )
            extra_schemas: dict[str, Any] = defs_container.get("$defs", {})
            for name, model_schema in extra_schemas.items():
                schemas.setdefault(name, model_schema)
        return schema


def create_app(
    *,
    db_path: Path | None = None,
    heartbeat_interval_s: float = 5.0,
    allowed_origin_ports: frozenset[int] = DEFAULT_ALLOWED_ORIGIN_PORTS,
    event_bus: EventBus | None = None,
) -> FastAPI:
    """Create the Faren FastAPI app without opening SQLite or touching disk until lifespan start."""
    if (
        isinstance(heartbeat_interval_s, bool)
        or not math.isfinite(heartbeat_interval_s)
        or heartbeat_interval_s <= 0.0
    ):
        raise ValueError(
            f"heartbeat_interval_s must be a positive finite number, got {heartbeat_interval_s!r}"
        )

    validated_ports = validate_port_allowlist(allowed_origin_ports)
    bus = event_bus if event_bus is not None else EventBus()

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        fastapi_app.state.shutting_down = False
        resolved_path = db_path if db_path is not None else resolve_default_db_path()
        db = Database(resolved_path)
        try:
            await db.initialize()
            fastapi_app.state.db = db
            yield
        finally:
            fastapi_app.state.shutting_down = True
            active_bus: EventBus | None = getattr(fastapi_app.state, "event_bus", None)
            if active_bus is not None:
                active_bus.close_all()
            fastapi_app.state.db = None
            await db.close()

    app = _FarenFastAPI(
        title="Faren API",
        version=__version__,
        lifespan=lifespan,
        openapi_url="/openapi.json",
        docs_url=None,
        redoc_url=None,
    )
    app.state.db = None
    app.state.db_path = db_path
    app.state.heartbeat_interval_s = heartbeat_interval_s
    app.state.allowed_origin_ports = validated_ports
    app.state.event_bus = bus
    app.state.shutting_down = False
    app.state.server = None

    app.add_middleware(LocalhostGuardMiddleware, allowed_origin_ports=validated_ports)

    @app.get("/api/health", response_model=HealthResponse, tags=["system"])
    async def health(request: Request) -> HealthResponse:
        db: Database | None = getattr(request.app.state, "db", None)
        if db is None:
            raise HTTPException(status_code=503, detail="Database is not initialized")
        journal_mode = await db.journal_mode()
        schema_version = await db.schema_version()
        return HealthResponse(
            status="ok",
            version=__version__,
            db_journal_mode=journal_mode,
            schema_version=schema_version,
        )

    app.include_router(create_sse_router())

    return app


__all__ = ["HealthResponse", "create_app"]
