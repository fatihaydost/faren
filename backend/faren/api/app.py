"""FastAPI application factory for Faren's localhost-only v1 API."""

from __future__ import annotations

import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from faren import __version__
from faren.api.security import (
    DEFAULT_ALLOWED_ORIGIN_PORTS,
    LocalhostGuardMiddleware,
    validate_port_allowlist,
)
from faren.storage.db import Database, resolve_default_db_path


class HealthResponse(BaseModel):
    """Read-only health check payload reporting SQLite WAL mode and schema version."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"]
    version: str
    db_journal_mode: str
    schema_version: str | None


def create_app(
    *,
    db_path: Path | None = None,
    heartbeat_interval_s: float = 5.0,
    allowed_origin_ports: frozenset[int] = DEFAULT_ALLOWED_ORIGIN_PORTS,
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

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        resolved_path = db_path if db_path is not None else resolve_default_db_path()
        db = Database(resolved_path)
        try:
            await db.initialize()
            fastapi_app.state.db = db
            yield
        finally:
            fastapi_app.state.db = None
            await db.close()

    app = FastAPI(
        title="Faren API",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.db = None
    app.state.db_path = db_path
    app.state.heartbeat_interval_s = heartbeat_interval_s
    app.state.allowed_origin_ports = validated_ports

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

    return app


__all__ = ["HealthResponse", "create_app"]
