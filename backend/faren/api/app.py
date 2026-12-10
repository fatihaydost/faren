"""FastAPI application factory for Faren's localhost-only v1 API."""

from __future__ import annotations

import logging
import math
import os
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import TypeAdapter
from pydantic.json_schema import models_json_schema

from faren import __version__
from faren.api.dto import (
    ChangeEventDTO,
    ChangeEventsListResponse,
    HealthResponse,
    RecordDTO,
    RecordsListResponse,
    RunTriggerRequest,
    RunTriggerResponse,
    SourceDetailDTO,
    SourceSummaryDTO,
)
from faren.api.security import (
    LocalhostGuardMiddleware,
    build_allowed_origin_ports,
    validate_port_allowlist,
)
from faren.api.sources_router import create_sources_router
from faren.api.sse import EventBus, create_sse_router
from faren.events import SSEEvent
from faren.fetch.http_fetcher import Tier1HttpFetcher
from faren.fetch.snapshot_store import SnapshotStore
from faren.fetch.ssrf import (
    FAREN_DEV_LOOPBACK_ORIGINS_ENV,
    FetchPolicy,
    format_dev_loopback_allow,
    parse_dev_loopback_origins,
)
from faren.sandbox.builtin_runner import BuiltinExtractorRunner
from faren.sources.builtin_extractors import create_default_builtin_registry
from faren.sources.orchestrator import SourceRunOrchestrator
from faren.storage.db import Database, resolve_default_db_path
from faren.storage.repositories import RunRepository

logger = logging.getLogger(__name__)

_SSE_UNION_ADAPTER: TypeAdapter[SSEEvent] = TypeAdapter(SSEEvent)

_M1_DTO_MODELS: tuple[type[Any], ...] = (
    HealthResponse,
    SourceSummaryDTO,
    SourceDetailDTO,
    RecordDTO,
    RecordsListResponse,
    ChangeEventDTO,
    ChangeEventsListResponse,
    RunTriggerRequest,
    RunTriggerResponse,
)


def _validate_bind_port(bind_port: int) -> int:
    if (
        isinstance(bind_port, bool)
        or not isinstance(bind_port, int)
        or not (1 <= bind_port <= 65535)
    ):
        raise ValueError(f"Invalid bind_port {bind_port!r}; expected int in 1..65535")
    return bind_port


def _resolve_default_snapshot_dir(resolved_db_path: Path) -> Path:
    if str(resolved_db_path) == ":memory:":
        return resolve_default_db_path().expanduser().resolve().parent / "snapshots"
    return resolved_db_path.expanduser().resolve().parent / "snapshots"


def _resolve_startup_fetch_policy(
    fetch_policy: FetchPolicy | None,
    *,
    bind_port: int,
) -> FetchPolicy:
    if fetch_policy is not None:
        if not isinstance(fetch_policy, FetchPolicy):
            raise TypeError(
                f"fetch_policy must be a FetchPolicy or None, got {type(fetch_policy).__name__}"
            )
        for allow_ip, allow_port in sorted(fetch_policy.dev_loopback_allow):
            if allow_port == bind_port:
                formatted = (
                    f"[{allow_ip}]:{allow_port}" if ":" in allow_ip else f"{allow_ip}:{allow_port}"
                )
                raise ValueError(
                    f"Dev loopback origin {formatted!r} matches Faren self API port {bind_port}"
                )
        return fetch_policy

    raw_env = os.environ.get(FAREN_DEV_LOOPBACK_ORIGINS_ENV)
    dev_loopback_allow = parse_dev_loopback_origins(raw_env, self_api_port=bind_port)
    return FetchPolicy(dev_loopback_allow=dev_loopback_allow)


class _FarenFastAPI(FastAPI):
    """FastAPI subclass that registers discriminated SSE union and M1 DTO schemas in OpenAPI."""

    def openapi(self) -> dict[str, Any]:
        if self.openapi_schema is not None:
            return self.openapi_schema
        schema = super().openapi()
        components = schema.setdefault("components", {})
        schemas = components.setdefault("schemas", {})

        sse_union_schema = _SSE_UNION_ADAPTER.json_schema(
            mode="serialization",
            ref_template="#/components/schemas/{model}",
        )
        sse_defs: dict[str, Any] = sse_union_schema.pop("$defs", {})
        for name, model_schema in sse_defs.items():
            schemas.setdefault(name, model_schema)
        sse_union_schema.setdefault("title", "SSEEvent")
        schemas["SSEEvent"] = sse_union_schema

        _, dto_defs_container = models_json_schema(
            [(model, "serialization") for model in _M1_DTO_MODELS],
            ref_template="#/components/schemas/{model}",
        )
        dto_defs: dict[str, Any] = dto_defs_container.get("$defs", {})
        for name, model_schema in dto_defs.items():
            schemas.setdefault(name, model_schema)

        return schema


def create_app(
    *,
    db_path: Path | None = None,
    heartbeat_interval_s: float = 5.0,
    bind_port: int = 8000,
    allowed_origin_ports: Iterable[int] | None = None,
    event_bus: EventBus | None = None,
    fetch_policy: FetchPolicy | None = None,
    snapshot_dir: Path | None = None,
    llm: Any = None,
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

    valid_bind_port = _validate_bind_port(bind_port)
    validated_ports = (
        build_allowed_origin_ports(valid_bind_port)
        if allowed_origin_ports is None
        else validate_port_allowlist(allowed_origin_ports)
    )
    bus = event_bus if event_bus is not None else EventBus()

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        fastapi_app.state.shutting_down = False
        active_policy = _resolve_startup_fetch_policy(fetch_policy, bind_port=valid_bind_port)
        dev_allow_list = format_dev_loopback_allow(active_policy.dev_loopback_allow)
        if dev_allow_list:
            logger.warning(
                "%s active; SSRF guard permits loopback fetches to: %s",
                FAREN_DEV_LOOPBACK_ORIGINS_ENV,
                ", ".join(dev_allow_list),
            )

        resolved_db_path = db_path if db_path is not None else resolve_default_db_path()
        resolved_snapshot_dir = (
            snapshot_dir
            if snapshot_dir is not None
            else _resolve_default_snapshot_dir(resolved_db_path)
        )
        db = Database(resolved_db_path)
        try:
            await db.initialize()
            swept_count = await db.run(
                lambda conn: RunRepository.sweep_stale_running(
                    conn,
                    finished_at=datetime.now(UTC),
                )
            )
            if swept_count > 0:
                logger.warning(
                    "Swept %d stale 'running' run(s) to 'interrupted' on startup",
                    swept_count,
                )

            snapshot_store = SnapshotStore(resolved_snapshot_dir)
            fetcher = Tier1HttpFetcher(policy=active_policy)
            sandbox_runner = BuiltinExtractorRunner(
                create_default_builtin_registry(),
                snapshot_store.open_reader,
            )
            orchestrator = SourceRunOrchestrator(
                db=db,
                fetcher=fetcher,
                snapshot_store=snapshot_store,
                sandbox_runner=sandbox_runner,
                event_publisher=bus,
                llm=llm,
            )

            fastapi_app.state.db = db
            fastapi_app.state.fetch_policy = active_policy
            fastapi_app.state.dev_loopback_allow = dev_allow_list
            fastapi_app.state.snapshot_store = snapshot_store
            fastapi_app.state.fetcher = fetcher
            fastapi_app.state.sandbox_runner = sandbox_runner
            fastapi_app.state.orchestrator = orchestrator
            yield
        finally:
            fastapi_app.state.shutting_down = True
            active_bus: EventBus | None = getattr(fastapi_app.state, "event_bus", None)
            if active_bus is not None:
                active_bus.close_all()
            active_runner: BuiltinExtractorRunner | None = getattr(
                fastapi_app.state, "sandbox_runner", None
            )
            if active_runner is not None:
                active_runner.close(wait=False)
            fastapi_app.state.orchestrator = None
            fastapi_app.state.sandbox_runner = None
            fastapi_app.state.fetcher = None
            fastapi_app.state.snapshot_store = None
            fastapi_app.state.fetch_policy = None
            fastapi_app.state.dev_loopback_allow = []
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
    app.state.bind_port = valid_bind_port
    app.state.heartbeat_interval_s = heartbeat_interval_s
    app.state.allowed_origin_ports = validated_ports
    app.state.event_bus = bus
    app.state.snapshot_dir = snapshot_dir
    app.state.fetch_policy = None
    app.state.dev_loopback_allow = []
    app.state.snapshot_store = None
    app.state.fetcher = None
    app.state.sandbox_runner = None
    app.state.orchestrator = None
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
        dev_allow: list[str] = list(getattr(request.app.state, "dev_loopback_allow", []))
        return HealthResponse(
            status="ok",
            version=__version__,
            db_journal_mode=journal_mode,
            schema_version=schema_version,
            dev_loopback_allow=dev_allow,
        )

    app.include_router(create_sse_router())
    app.include_router(create_sources_router())

    return app


__all__ = ["HealthResponse", "create_app"]
