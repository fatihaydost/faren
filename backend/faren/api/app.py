"""FastAPI application factory for Faren's localhost-only v1 API."""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import os
import tempfile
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
from faren.llm.budget_store import SqliteTokenBudgetStore
from faren.sandbox.base import (
    SandboxConfigurationError,
    SandboxRequest,
    SandboxRunner,
    SandboxRunResult,
)
from faren.sandbox.builtin_runner import BuiltinExtractorRunner
from faren.sandbox.dispatcher import DispatchingSandboxRunner
from faren.sandbox.docker_config import DockerSandboxConfig
from faren.sandbox.docker_runner import (
    DEFAULT_MAX_CONCURRENT_SANDBOXES,
    DockerSandboxRunner,
    ReapReport,
)
from faren.sandbox.image_builder import SANDBOX_IMAGE_ID_FILENAME
from faren.sources.builtin_extractors import create_default_builtin_registry
from faren.sources.orchestrator import SourceRunOrchestrator
from faren.storage.db import Database, resolve_default_db_path
from faren.storage.instance_lock import INSTANCE_LOCK_FILENAME, DataDirInstanceLock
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


class _UnavailableCodeSandboxRunner:
    """Fail-closed ``SandboxRunner`` used when sandbox pin/config validation fails at startup."""

    def __init__(self, reason: str) -> None:
        self._reason = reason

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        if request.extractor.kind != "code":
            raise SandboxConfigurationError(
                f"_UnavailableCodeSandboxRunner only accepts extractor kind='code', "
                f"got {request.extractor.kind!r}"
            )
        return SandboxRunResult(
            status="sandbox_unavailable",
            records=[],
            logs=[],
            exit_code=-1,
            oom_killed=False,
            duration_s=0.0,
            stderr_tail=self._reason,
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


def _resolve_default_sandbox_run_dir(resolved_db_path: Path) -> Path:
    if str(resolved_db_path) == ":memory:":
        return resolve_default_db_path().expanduser().resolve().parent / "sandbox-runs"
    return resolved_db_path.expanduser().resolve().parent / "sandbox-runs"


def _resolve_lifespan_paths(
    *,
    resolved_db_path: Path,
    snapshot_dir: Path | None,
    sandbox_run_base_dir: Path | None,
    ephemeral_mem_root: str | None,
) -> tuple[Path, Path, Path | None]:
    """Resolve snapshot, sandbox run, and persisted Image ID paths synchronously."""
    if str(resolved_db_path) == ":memory:":
        mem_root = Path(ephemeral_mem_root).resolve() if ephemeral_mem_root is not None else None
        resolved_snapshot_dir = (
            snapshot_dir
            if snapshot_dir is not None
            else (
                mem_root / "snapshots"
                if mem_root is not None
                else _resolve_default_snapshot_dir(resolved_db_path)
            )
        )
        resolved_sandbox_run_dir = (
            sandbox_run_base_dir.expanduser().resolve()
            if sandbox_run_base_dir is not None
            else (
                mem_root / "sandbox-runs"
                if mem_root is not None
                else _resolve_default_sandbox_run_dir(resolved_db_path)
            )
        )
        return resolved_snapshot_dir, resolved_sandbox_run_dir, None

    data_dir = resolved_db_path.expanduser().resolve().parent
    resolved_snapshot_dir = (
        snapshot_dir
        if snapshot_dir is not None
        else _resolve_default_snapshot_dir(resolved_db_path)
    )
    resolved_sandbox_run_dir = _resolve_sandbox_run_dir(sandbox_run_base_dir, resolved_db_path)
    return resolved_snapshot_dir, resolved_sandbox_run_dir, data_dir


def _resolve_sandbox_run_dir(
    sandbox_run_base_dir: Path | None,
    resolved_db_path: Path,
) -> Path:
    if sandbox_run_base_dir is not None:
        return sandbox_run_base_dir.expanduser().resolve()
    return _resolve_default_sandbox_run_dir(resolved_db_path)


async def _close_runner_safely(runner: object) -> None:
    close_fn = getattr(runner, "close", None)
    if not callable(close_fn):
        return
    try:
        outcome = close_fn()
        if inspect.isawaitable(outcome):
            await outcome
    except Exception:
        logger.warning(
            "Failed to close sandbox runner %s during shutdown",
            type(runner).__name__,
            exc_info=True,
        )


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
    sandbox_run_base_dir: Path | None = None,
    docker_bin: str | None = None,
    docker_runner: SandboxRunner | None = None,
    sandbox_runner: SandboxRunner | None = None,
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
    if sandbox_runner is not None and docker_runner is not None:
        raise ValueError("Cannot specify both sandbox_runner and docker_runner")
    if sandbox_runner is not None and not isinstance(sandbox_runner, SandboxRunner):
        raise TypeError(
            f"sandbox_runner must implement SandboxRunner, got {type(sandbox_runner).__name__}"
        )
    if docker_runner is not None and not isinstance(docker_runner, SandboxRunner):
        raise TypeError(
            f"docker_runner must implement SandboxRunner, got {type(docker_runner).__name__}"
        )
    if sandbox_run_base_dir is not None and not isinstance(sandbox_run_base_dir, Path):
        raise TypeError(
            "sandbox_run_base_dir must be a Path or None, "
            f"got {type(sandbox_run_base_dir).__name__}"
        )
    if docker_bin is not None and not isinstance(docker_bin, str):
        raise TypeError(f"docker_bin must be a str or None, got {type(docker_bin).__name__}")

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
        is_memory_db = str(resolved_db_path) == ":memory:"
        ephemeral_mem_dir: tempfile.TemporaryDirectory[str] | None = None
        instance_lock: DataDirInstanceLock | None = None
        if is_memory_db and (snapshot_dir is None or sandbox_run_base_dir is None):
            ephemeral_mem_dir = tempfile.TemporaryDirectory(prefix="faren-mem-")

        try:
            resolved_snapshot_dir, resolved_sandbox_run_dir, data_dir = _resolve_lifespan_paths(
                resolved_db_path=resolved_db_path,
                snapshot_dir=snapshot_dir,
                sandbox_run_base_dir=sandbox_run_base_dir,
                ephemeral_mem_root=ephemeral_mem_dir.name
                if ephemeral_mem_dir is not None
                else None,
            )
            if data_dir is not None:
                instance_lock = DataDirInstanceLock(data_dir / INSTANCE_LOCK_FILENAME)
                instance_lock.acquire()
                persisted_image_id_path: Path | None = data_dir / SANDBOX_IMAGE_ID_FILENAME
            else:
                persisted_image_id_path = None

            db = Database(resolved_db_path)
            created_sandbox_runner: SandboxRunner | None = None
            created_builtin_runner: BuiltinExtractorRunner | None = None
            created_docker_runner: DockerSandboxRunner | None = None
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

                llm_budget_store = SqliteTokenBudgetStore(db)
                (
                    expired_budget_count,
                    pruned_budget_count,
                ) = await llm_budget_store.expire_stale_reservations()
                if expired_budget_count > 0:
                    logger.warning(
                        "Expired %d stale 'reserved' llm_budget_ledger row(s) on startup",
                        expired_budget_count,
                    )
                if pruned_budget_count > 0:
                    logger.info(
                        "Pruned %d old terminal llm_budget_ledger row(s) on startup",
                        pruned_budget_count,
                    )

                snapshot_store = SnapshotStore(resolved_snapshot_dir)
                fetcher = Tier1HttpFetcher(policy=active_policy)

                sandbox_semaphore: asyncio.Semaphore | None = None
                active_docker_runner: SandboxRunner | None = None
                active_sandbox_runner: SandboxRunner
                if sandbox_runner is not None:
                    active_sandbox_runner = sandbox_runner
                else:
                    created_builtin_runner = BuiltinExtractorRunner(
                        create_default_builtin_registry(),
                        snapshot_store.open_reader,
                    )
                    if docker_runner is not None:
                        active_docker_runner = docker_runner
                    else:
                        sandbox_semaphore = asyncio.Semaphore(DEFAULT_MAX_CONCURRENT_SANDBOXES)
                        try:
                            docker_config = DockerSandboxConfig.from_env(
                                resolved_sandbox_run_dir,
                                persisted_image_id_path=persisted_image_id_path,
                                docker_bin=docker_bin,
                            )
                        except ValueError as cfg_exc:
                            reason = (
                                f"Invalid Docker sandbox configuration/pin "
                                f"(rebuild with `uv run faren sandbox build`): {cfg_exc}"
                            )
                            logger.error(
                                "%s; continuing with built-in extractors available",
                                reason,
                            )
                            active_docker_runner = _UnavailableCodeSandboxRunner(reason)
                        else:
                            created_docker_runner = DockerSandboxRunner(
                                config=docker_config,
                                reader_factory=snapshot_store.open_reader,
                                semaphore=sandbox_semaphore,
                            )
                            active_docker_runner = created_docker_runner

                    reap_fn = getattr(active_docker_runner, "reap_orphans", None)
                    if callable(reap_fn):
                        try:
                            reap_outcome = reap_fn()
                            reap_report = (
                                await reap_outcome
                                if inspect.isawaitable(reap_outcome)
                                else reap_outcome
                            )
                        except Exception:
                            logger.warning(
                                "Startup orphan sandbox reap failed; continuing without Docker",
                                exc_info=True,
                            )
                        else:
                            if isinstance(reap_report, ReapReport):
                                if not reap_report.docker_available:
                                    logger.warning(
                                        "Docker sandbox unavailable during startup orphan reap "
                                        "(run_base_dir=%s, stale_run_dirs_removed=%d); "
                                        "continuing with built-in extractors available",
                                        resolved_sandbox_run_dir,
                                        reap_report.run_dirs_removed,
                                    )
                                elif (
                                    reap_report.containers_removed > 0
                                    or reap_report.run_dirs_removed > 0
                                ):
                                    logger.warning(
                                        "Reaped %d orphan sandbox container(s) and %d stale "
                                        "run dir(s) on startup",
                                        reap_report.containers_removed,
                                        reap_report.run_dirs_removed,
                                    )

                    active_sandbox_runner = DispatchingSandboxRunner(
                        builtin_runner=created_builtin_runner,
                        code_runner=active_docker_runner,
                    )
                    created_sandbox_runner = active_sandbox_runner

                orchestrator = SourceRunOrchestrator(
                    db=db,
                    fetcher=fetcher,
                    snapshot_store=snapshot_store,
                    sandbox_runner=active_sandbox_runner,
                    event_publisher=bus,
                    llm=llm,
                )

                fastapi_app.state.db = db
                fastapi_app.state.instance_lock = instance_lock
                fastapi_app.state.llm_budget_store = llm_budget_store
                fastapi_app.state.fetch_policy = active_policy
                fastapi_app.state.dev_loopback_allow = dev_allow_list
                fastapi_app.state.snapshot_store = snapshot_store
                fastapi_app.state.fetcher = fetcher
                fastapi_app.state.sandbox_semaphore = sandbox_semaphore
                fastapi_app.state.docker_runner = active_docker_runner
                fastapi_app.state.sandbox_runner = active_sandbox_runner
                fastapi_app.state.sandbox_run_base_dir = resolved_sandbox_run_dir
                fastapi_app.state.orchestrator = orchestrator
                yield
            finally:
                fastapi_app.state.shutting_down = True
                active_bus: EventBus | None = getattr(fastapi_app.state, "event_bus", None)
                if active_bus is not None:
                    active_bus.close_all()
                runners_to_close: list[object] = []
                seen_runner_ids: set[int] = set()
                fallback_runners: tuple[object, ...] = (
                    ()
                    if created_sandbox_runner is not None
                    else (created_docker_runner, created_builtin_runner)
                )
                for candidate in (
                    getattr(fastapi_app.state, "sandbox_runner", None),
                    created_sandbox_runner,
                    *fallback_runners,
                ):
                    if candidate is not None and id(candidate) not in seen_runner_ids:
                        seen_runner_ids.add(id(candidate))
                        runners_to_close.append(candidate)
                for candidate in runners_to_close:
                    await _close_runner_safely(candidate)
                fastapi_app.state.orchestrator = None
                fastapi_app.state.sandbox_runner = None
                fastapi_app.state.docker_runner = None
                fastapi_app.state.sandbox_semaphore = None
                fastapi_app.state.sandbox_run_base_dir = sandbox_run_base_dir
                fastapi_app.state.fetcher = None
                fastapi_app.state.snapshot_store = None
                fastapi_app.state.fetch_policy = None
                fastapi_app.state.dev_loopback_allow = []
                fastapi_app.state.llm_budget_store = None
                fastapi_app.state.instance_lock = None
                fastapi_app.state.db = None
                await db.close()
        finally:
            if instance_lock is not None:
                instance_lock.release()
            if ephemeral_mem_dir is not None:
                ephemeral_mem_dir.cleanup()

    app = _FarenFastAPI(
        title="Faren API",
        version=__version__,
        lifespan=lifespan,
        openapi_url="/openapi.json",
        docs_url=None,
        redoc_url=None,
    )
    app.state.db = None
    app.state.instance_lock = None
    app.state.llm_budget_store = None
    app.state.db_path = db_path
    app.state.bind_port = valid_bind_port
    app.state.heartbeat_interval_s = heartbeat_interval_s
    app.state.allowed_origin_ports = validated_ports
    app.state.event_bus = bus
    app.state.snapshot_dir = snapshot_dir
    app.state.sandbox_run_base_dir = sandbox_run_base_dir
    app.state.fetch_policy = None
    app.state.dev_loopback_allow = []
    app.state.snapshot_store = None
    app.state.fetcher = None
    app.state.sandbox_semaphore = None
    app.state.docker_runner = None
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
