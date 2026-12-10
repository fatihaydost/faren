"""Tests for DispatchingSandboxRunner, sandbox_unavailable no-drift, and lifespan wiring."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import logging
import os
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import httpx
import pytest
from fastapi import FastAPI

from faren.api.app import create_app
from faren.api.dto import HealthResponse, RunTriggerResponse, SourceDetailDTO
from faren.events import (
    DiffComputedEvent,
    ExtractCompletedEvent,
    FetchCompletedEvent,
    HealthChangedEvent,
    RunFinishedEvent,
    RunStartedEvent,
    SSEEvent,
)
from faren.fetch.http_fetcher import FetchedDocument
from faren.fetch.snapshot_store import SnapshotStore
from faren.sandbox import (
    DEFAULT_MAX_CONCURRENT_SANDBOXES,
    FAREN_DOCKER_BIN_ENV,
    BuiltinExtractorRegistry,
    BuiltinExtractorRunner,
    DispatchingSandboxRunner,
    DockerSandboxConfig,
    DockerSandboxRunner,
    ReapReport,
    SandboxConfigurationError,
    SandboxRequest,
    SandboxRunner,
    SandboxRunResult,
)
from faren.sources.builtin_extractors import (
    build_fixture_announcements_spec,
)
from faren.sources.models import (
    BuiltinExtractorRef,
    ExtractorCode,
    FetchPlan,
    SnapshotBundle,
)
from faren.sources.orchestrator import SourceRunOrchestrator
from faren.storage.db import Database, resolve_default_db_path
from faren.storage.repositories import (
    ChangeEventRepository,
    RecordRepository,
    RunRepository,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.testing.forbidden_llm import ForbiddenLLM

_T0 = datetime(2026, 12, 10, 8, 0, 0, tzinfo=UTC)
_SAMPLE_HTML = (
    b"<html><body><section id='announcements-list'>"
    b"<article class='announcement-card' data-id='ann-01'>"
    b"<h3 class='announcement-title'><a class='announcement-link' href='/a/1'>Alpha Grant</a></h3>"
    b"<span class='announcement-deadline'>2026-07-01</span>"
    b"<span class='announcement-stipend'>1500</span>"
    b"</article>"
    b"<article class='announcement-card' data-id='ann-02'>"
    b"<h3 class='announcement-title'><a class='announcement-link' href='/a/2'>Beta Grant</a></h3>"
    b"<span class='announcement-deadline'>2026-08-01</span>"
    b"<span class='announcement-stipend'>2000</span>"
    b"</article>"
    b"</section></body></html>"
)
_JSON_WRITE_HEADERS: dict[str, str] = {
    "Origin": "http://localhost:5173",
    "Content-Type": "application/json",
}


class _AdvancingClock:
    """Deterministic monotonic UTC clock advancing 1s per call."""

    def __init__(self, start: datetime = _T0) -> None:
        self._current = start

    def __call__(self) -> datetime:
        value = self._current
        self._current = self._current + timedelta(seconds=1)
        return value


class _RecordingRunner:
    """Test double implementing SandboxRunner with an async close() hook."""

    def __init__(
        self,
        result: SandboxRunResult,
        *,
        close_error: Exception | None = None,
    ) -> None:
        self.result = result
        self.requests: list[SandboxRequest] = []
        self.close_calls: int = 0
        self._close_error = close_error

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        self.requests.append(request)
        return self.result

    async def close(self) -> None:
        self.close_calls += 1
        await asyncio.sleep(0)
        if self._close_error is not None:
            raise self._close_error


class _SyncCloseRecordingRunner:
    """Test double implementing SandboxRunner with a synchronous close() hook."""

    def __init__(
        self,
        result: SandboxRunResult,
        *,
        close_error: Exception | None = None,
    ) -> None:
        self.result = result
        self.requests: list[SandboxRequest] = []
        self.close_calls: int = 0
        self._close_error = close_error

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        self.requests.append(request)
        return self.result

    def close(self) -> None:
        self.close_calls += 1
        if self._close_error is not None:
            raise self._close_error


class _StaticFetcher:
    """Deterministic fetcher returning the sample announcements HTML."""

    def __init__(self, payload: bytes = _SAMPLE_HTML) -> None:
        self._payload = payload

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        return [
            FetchedDocument(
                url=plan.seed_urls[0],
                status_code=200,
                content_type="text/html; charset=utf-8",
                raw_bytes=self._payload,
                sha256=hashlib.sha256(self._payload).hexdigest(),
            )
        ]


class _CommitCheckingEventSpy:
    """Spy EventPublisher verifying SQLite commit precedes every published SSE event."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self.events: list[SSEEvent] = []

    def publish(self, event: SSEEvent) -> int:
        self.events.append(event)
        conn = sqlite3.connect(f"file:{self._db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            if isinstance(event, RunFinishedEvent):
                row = RunRepository.get(conn, event.run_id)
                assert row is not None
                assert row.status == event.payload.status
                assert row.finished_at is not None
        finally:
            conn.close()
        return 1


@asynccontextmanager
async def _lifespan_client(
    app: FastAPI,
    *,
    base_url: str = "http://127.0.0.1:8000",
) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=base_url) as client,
    ):
        yield client


def _sample_bundle(tmp_path: Path) -> tuple[SnapshotStore, SnapshotBundle]:
    store = SnapshotStore(tmp_path / "snapshots")
    doc = FetchedDocument(
        url="https://example.org/announcements",
        status_code=200,
        content_type="text/html; charset=utf-8",
        raw_bytes=_SAMPLE_HTML,
        sha256=hashlib.sha256(_SAMPLE_HTML).hexdigest(),
    )
    bundle = store.save_bundle(
        source_id="src_dispatch",
        documents=[doc],
        fetched_at=_T0,
        bundle_id="bnd_dispatch_001",
    )
    return store, bundle


def test_conftest_disables_host_docker_for_non_docker_tests(tmp_path: Path) -> None:
    """Autouse fixture disables host Docker CLI and sandbox modules stay free of forbidden imports."""  # noqa: E501
    assert (
        os.environ.get(FAREN_DOCKER_BIN_ENV)
        == "/nonexistent/faren-docker-disabled-in-non-docker-tests"
    )
    cfg = DockerSandboxConfig.from_env(tmp_path / "sandbox-runs")
    assert cfg.docker_bin == "/nonexistent/faren-docker-disabled-in-non-docker-tests"

    sandbox_dir = Path(__file__).resolve().parents[1] / "faren" / "sandbox"
    for py_file in sorted(sandbox_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name != "faren.sandbox.image"
                    assert not alias.name.startswith("faren.sandbox.image.")
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module != "faren.sandbox.image"
                assert not node.module.startswith("faren.sandbox.image.")


async def test_dispatcher_routes_by_extractor_kind_and_rejects_missing_runner(
    tmp_path: Path,
) -> None:
    """BuiltinExtractorRef -> builtin_runner only; ExtractorCode -> code_runner only."""
    store, bundle = _sample_bundle(tmp_path)

    builtin_result = SandboxRunResult(
        status="ok",
        records=[{"id": "builtin-1"}],
        exit_code=0,
        duration_s=0.01,
    )
    code_result = SandboxRunResult(
        status="ok",
        records=[{"id": "code-1"}],
        exit_code=0,
        duration_s=0.02,
    )

    builtin_stub = _SyncCloseRecordingRunner(builtin_result)
    code_stub = _RecordingRunner(code_result)

    dispatcher = DispatchingSandboxRunner(
        builtin_runner=builtin_stub,
        code_runner=code_stub,
    )
    assert isinstance(dispatcher, SandboxRunner)
    assert dispatcher.builtin_runner is builtin_stub
    assert dispatcher.code_runner is code_stub

    builtin_req = SandboxRequest(
        run_id="run_builtin_01",
        extractor=BuiltinExtractorRef(builtin_id="fixture_announcements_v1"),
        snapshot=bundle,
    )
    code_req = SandboxRequest(
        run_id="run_code_01",
        extractor=ExtractorCode(source="def extract(reader, log):\n    return []\n"),
        snapshot=bundle,
    )

    res_builtin = await dispatcher.run(builtin_req)
    assert res_builtin == builtin_result
    assert builtin_stub.requests == [builtin_req]
    assert code_stub.requests == []

    res_code = await dispatcher.run(code_req)
    assert res_code == code_result
    assert code_stub.requests == [code_req]
    assert builtin_stub.requests == [builtin_req]

    await dispatcher.close()
    assert builtin_stub.close_calls == 1
    assert code_stub.close_calls == 1

    # Missing code_runner raises SandboxConfigurationError on ExtractorCode.
    builtin_only = DispatchingSandboxRunner(builtin_runner=builtin_stub, code_runner=None)
    assert (await builtin_only.run(builtin_req)) == builtin_result
    with pytest.raises(SandboxConfigurationError, match="code"):
        await builtin_only.run(code_req)

    # Missing builtin_runner raises SandboxConfigurationError on BuiltinExtractorRef.
    code_only = DispatchingSandboxRunner(builtin_runner=None, code_runner=code_stub)
    assert (await code_only.run(code_req)) == code_result
    with pytest.raises(SandboxConfigurationError, match="builtin"):
        await code_only.run(builtin_req)

    # Concrete runner mismatches and non-SandboxRunner objects fail fast.
    real_builtin = BuiltinExtractorRunner(BuiltinExtractorRegistry(), store.open_reader)
    real_docker = DockerSandboxRunner(
        config=DockerSandboxConfig(run_base_dir=tmp_path / "runs"),
        reader_factory=store.open_reader,
    )
    try:
        with pytest.raises(SandboxConfigurationError):
            DispatchingSandboxRunner(builtin_runner=real_docker, code_runner=code_stub)
        with pytest.raises(SandboxConfigurationError):
            DispatchingSandboxRunner(builtin_runner=builtin_stub, code_runner=real_builtin)
        with pytest.raises(SandboxConfigurationError):
            DispatchingSandboxRunner(builtin_runner=cast(SandboxRunner, object()))
        with pytest.raises(SandboxConfigurationError):
            DispatchingSandboxRunner(code_runner=cast(SandboxRunner, "invalid"))
    finally:
        real_builtin.close(wait=True)
        await real_docker.close()

    # close() deduplicates shared runners and still closes remaining runner when one fails.
    shared = _RecordingRunner(builtin_result)
    shared_dispatcher = DispatchingSandboxRunner(builtin_runner=shared, code_runner=shared)
    await shared_dispatcher.close()
    assert shared.close_calls == 1

    failing_code = _RecordingRunner(code_result, close_error=RuntimeError("code close failed"))
    healthy_builtin = _SyncCloseRecordingRunner(builtin_result)
    mixed_dispatcher = DispatchingSandboxRunner(
        builtin_runner=healthy_builtin,
        code_runner=failing_code,
    )
    with pytest.raises(RuntimeError, match="code close failed"):
        await mixed_dispatcher.close()
    assert failing_code.close_calls == 1
    assert healthy_builtin.close_calls == 1


async def test_orchestrator_commits_sandbox_unavailable_status_without_health_drift(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """sandbox_unavailable finalizes run with dedicated status without health drift or incidents."""
    db_path = tmp_path / "unavailable.db"
    db = Database(db_path)
    await db.initialize()
    try:
        base_spec = build_fixture_announcements_spec("http://127.0.0.1:8765/announcements")
        code_spec = base_spec.model_copy(
            update={
                "extractor": ExtractorCode(
                    source="def extract(reader, log):\n    return []\n",
                )
            }
        )

        def _seed(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_code_healthy",
                    name="Code Source Healthy",
                    seed_url="http://127.0.0.1:8765/announcements",
                    active_spec_version=1,
                    graduation_state="scripted",
                    health_state="healthy",
                    consecutive_suspect_runs=0,
                    created_at=_T0,
                    updated_at=_T0,
                ),
            )
            SourceSpecRepository.insert(conn, "src_code_healthy", code_spec, created_at=_T0)

            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_code_suspect",
                    name="Code Source Already Suspect",
                    seed_url="http://127.0.0.1:8765/announcements",
                    active_spec_version=1,
                    graduation_state="scripted",
                    health_state="suspect",
                    consecutive_suspect_runs=2,
                    created_at=_T0,
                    updated_at=_T0,
                ),
            )
            SourceSpecRepository.insert(conn, "src_code_suspect", code_spec, created_at=_T0)

        await db.run(_seed)

        store = SnapshotStore(tmp_path / "snapshots")
        fetcher = _StaticFetcher()
        spy = _CommitCheckingEventSpy(db_path)
        unavailable_runner = _RecordingRunner(
            SandboxRunResult(
                status="sandbox_unavailable",
                records=[],
                exit_code=-1,
                duration_s=0.01,
                stderr_tail="Cannot connect to Docker daemon",
            )
        )
        orchestrator = SourceRunOrchestrator(
            db=db,
            fetcher=fetcher,
            snapshot_store=store,
            sandbox_runner=unavailable_runner,
            event_publisher=spy,
            llm=ForbiddenLLM(),
            clock=_AdvancingClock(),
        )

        with caplog.at_level(logging.WARNING, logger="faren.sources.orchestrator"):
            result = await orchestrator.run_source("src_code_healthy")

        assert result.status == "sandbox_unavailable"
        assert result.records_extracted == 0
        assert result.changes_detected == 0
        assert result.error_message is not None
        assert "sandbox_unavailable" in result.error_message
        assert "Cannot connect to Docker daemon" in result.error_message
        assert "\n" not in result.error_message

        source_after = await db.run(lambda conn: SourceRepository.get(conn, "src_code_healthy"))
        assert source_after is not None
        assert source_after.health_state == "healthy"
        assert source_after.consecutive_suspect_runs == 0
        assert source_after.is_stale is False
        assert source_after.last_run_at is not None

        run_row = await db.run(lambda conn: RunRepository.get(conn, result.run_id))
        assert run_row is not None
        assert run_row.status == "sandbox_unavailable"
        assert run_row.error_message == result.error_message
        assert run_row.health_metrics is None

        incidents = await db.run(
            lambda conn: ChangeEventRepository.list_for_run(conn, result.run_id)
        )
        assert incidents == []

        event_types = [evt.type for evt in spy.events]
        assert event_types == ["run.started", "fetch.completed", "run.finished"]
        assert not any(isinstance(evt, ExtractCompletedEvent) for evt in spy.events)
        assert not any(isinstance(evt, DiffComputedEvent) for evt in spy.events)
        assert not any(isinstance(evt, HealthChangedEvent) for evt in spy.events)
        assert isinstance(spy.events[0], RunStartedEvent)
        assert isinstance(spy.events[1], FetchCompletedEvent)
        assert spy.events[1].payload.status == "ok"
        healthy_finished = spy.events[2]
        assert isinstance(healthy_finished, RunFinishedEvent)
        assert healthy_finished.payload.status == "sandbox_unavailable"
        assert healthy_finished.payload.health_state == "healthy"
        assert healthy_finished.payload.is_stale is False

        # Already-suspect source (2/3) must NOT escalate to needs_attention on sandbox_unavailable.
        spy.events.clear()
        suspect_res = await orchestrator.run_source("src_code_suspect")
        assert suspect_res.status == "sandbox_unavailable"
        assert suspect_res.error_message is not None
        assert "sandbox_unavailable" in suspect_res.error_message
        suspect_after = await db.run(lambda conn: SourceRepository.get(conn, "src_code_suspect"))
        assert suspect_after is not None
        assert suspect_after.health_state == "suspect"
        assert suspect_after.consecutive_suspect_runs == 2
        suspect_incidents = await db.run(
            lambda conn: ChangeEventRepository.list_for_run(conn, suspect_res.run_id)
        )
        assert suspect_incidents == []
        assert [evt.type for evt in spy.events] == [
            "run.started",
            "fetch.completed",
            "run.finished",
        ]
        suspect_finished = spy.events[2]
        assert isinstance(suspect_finished, RunFinishedEvent)
        assert suspect_finished.payload.health_state == "suspect"
        assert suspect_finished.payload.is_stale is True

        # Raw multi-line host tracebacks and paths are sanitized to a bounded single line.
        unavailable_runner.result = SandboxRunResult(
            status="sandbox_unavailable",
            records=[],
            exit_code=-1,
            duration_s=0.01,
            stderr_tail=(
                "Traceback (most recent call last):\n"
                '  File "/home/alice/secret/docker_runner.py", line 99, in _run\n'
                '    exec_fn("/usr/local/bin/docker")\n'
                "OSError: /home/alice/secret/docker.sock permission denied " + ("z" * 400)
            ),
        )
        sanitized_res = await orchestrator.run_source("src_code_healthy")
        assert sanitized_res.status == "sandbox_unavailable"
        assert sanitized_res.error_message is not None
        assert sanitized_res.error_message.startswith("sandbox_unavailable: ")
        assert "\n" not in sanitized_res.error_message
        assert "Traceback" not in sanitized_res.error_message
        assert "/home/alice" not in sanitized_res.error_message
        assert len(sanitized_res.error_message) <= 300

        # Empty stderr_tail falls back cleanly without breaking prefix format.
        unavailable_runner.result = SandboxRunResult(
            status="sandbox_unavailable",
            records=[],
            exit_code=-1,
            duration_s=0.01,
            stderr_tail="   \n  ",
        )
        empty_res = await orchestrator.run_source("src_code_healthy")
        assert empty_res.status == "sandbox_unavailable"
        assert empty_res.error_message is not None
        assert empty_res.error_message.startswith("sandbox_unavailable: ")
        assert len(empty_res.error_message) > len("sandbox_unavailable: ")
    finally:
        await db.close()


async def test_app_starts_and_runs_builtin_source_when_docker_unavailable(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """FastAPI starts cleanly without Docker, scopes run_base_dir under tmp_path, runs builtin, and interrupts code without drift."""  # noqa: E501
    db_file = tmp_path / "app.db"
    expected_run_base_dir = (tmp_path / "sandbox-runs").resolve()

    app = create_app(
        db_path=db_file,
        docker_bin="/nonexistent/docker-missing",
        llm=ForbiddenLLM(),
    )

    # create_app() must remain disk-free before lifespan starts.
    assert not db_file.exists()
    assert not expected_run_base_dir.exists()

    with caplog.at_level(logging.WARNING, logger="faren.api.app"):
        async with _lifespan_client(app) as client:
            health_resp = await client.get("/api/health")
            assert health_resp.status_code == 200
            health = HealthResponse.model_validate(health_resp.json())
            assert health.status == "ok"

            assert isinstance(app.state.sandbox_runner, DispatchingSandboxRunner)
            assert isinstance(app.state.sandbox_runner.builtin_runner, BuiltinExtractorRunner)
            assert isinstance(app.state.sandbox_runner.code_runner, DockerSandboxRunner)
            assert app.state.docker_runner is app.state.sandbox_runner.code_runner
            assert app.state.sandbox_runner.code_runner.config.run_base_dir == expected_run_base_dir
            assert (
                app.state.sandbox_runner.code_runner.config.docker_bin
                == "/nonexistent/docker-missing"
            )
            assert app.state.sandbox_semaphore is not None
            assert DEFAULT_MAX_CONCURRENT_SANDBOXES == 2

            # Seed one builtin source and one code source.
            builtin_spec = build_fixture_announcements_spec("http://127.0.0.1:8765/builtin")
            code_spec = builtin_spec.model_copy(
                update={
                    "fetch_plan": FetchPlan(seed_urls=["http://127.0.0.1:8765/code"]),
                    "extractor": ExtractorCode(
                        source="def extract(reader, log):\n    return []\n",
                    ),
                }
            )

            def _seed(conn: sqlite3.Connection) -> None:
                SourceRepository.insert(
                    conn,
                    SourceRow(
                        source_id="src_builtin",
                        name="Builtin Source",
                        seed_url="http://127.0.0.1:8765/builtin",
                        active_spec_version=1,
                        graduation_state="scripted",
                        created_at=_T0,
                        updated_at=_T0,
                    ),
                )
                SourceSpecRepository.insert(conn, "src_builtin", builtin_spec, created_at=_T0)

                SourceRepository.insert(
                    conn,
                    SourceRow(
                        source_id="src_code",
                        name="Code Source",
                        seed_url="http://127.0.0.1:8765/code",
                        active_spec_version=1,
                        graduation_state="scripted",
                        created_at=_T0,
                        updated_at=_T0,
                    ),
                )
                SourceSpecRepository.insert(conn, "src_code", code_spec, created_at=_T0)

            await app.state.db.run(_seed)

            # Use the app's real DispatchingSandboxRunner with a deterministic fetcher.
            app.state.orchestrator = SourceRunOrchestrator(
                db=app.state.db,
                fetcher=_StaticFetcher(),
                snapshot_store=app.state.snapshot_store,
                sandbox_runner=app.state.sandbox_runner,
                event_publisher=app.state.event_bus,
                llm=ForbiddenLLM(),
            )

            # 1. Builtin source runs cleanly end-to-end even though Docker is unavailable.
            builtin_resp = await client.post(
                "/api/sources/src_builtin/run",
                headers=_JSON_WRITE_HEADERS,
                content=b"{}",
            )
            assert builtin_resp.status_code == 200
            builtin_payload = RunTriggerResponse.model_validate(builtin_resp.json())
            assert builtin_payload.status == "ok"
            assert builtin_payload.records_extracted == 2
            assert builtin_payload.health_state == "healthy"
            assert builtin_payload.is_stale is False

            persisted_records = await app.state.db.run(
                lambda conn: RecordRepository.list_all(conn, "src_builtin", status="active")
            )
            assert [rec.record_key for rec in persisted_records] == ["ann-01", "ann-02"]

            # 2. Code source finishes as sandbox_unavailable and stays healthy without drift.
            code_resp = await client.post(
                "/api/sources/src_code/run",
                headers=_JSON_WRITE_HEADERS,
                content=b"{}",
            )
            assert code_resp.status_code == 200
            code_payload = RunTriggerResponse.model_validate(code_resp.json())
            assert code_payload.status == "sandbox_unavailable"
            assert code_payload.records_extracted == 0
            assert code_payload.changes_detected == 0
            assert code_payload.health_state == "healthy"
            assert code_payload.is_stale is False

            detail_resp = await client.get("/api/sources/src_code")
            assert detail_resp.status_code == 200
            detail = SourceDetailDTO.model_validate(detail_resp.json())
            assert detail.health_state == "healthy"
            assert detail.consecutive_suspect_runs == 0
            assert detail.last_run_status == "sandbox_unavailable"
            assert detail.last_error_message is not None
            assert "sandbox_unavailable" in detail.last_error_message
            assert "\n" not in detail.last_error_message

    assert any("Docker sandbox unavailable" in rec.message for rec in caplog.records)
    assert app.state.sandbox_runner is None
    assert app.state.docker_runner is None


async def test_create_app_supports_memory_db_reap_hook_and_runner_injection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify :memory: run_base_dir fallback, docker_runner startup reap+close, and sandbox_runner injection."""  # noqa: E501
    # 1. :memory: DB receives an isolated ephemeral tempdir (never touching default_data).
    fake_default_db = tmp_path / "default_data" / "faren.db"
    monkeypatch.setenv("FAREN_DB_PATH", str(fake_default_db))
    mem_app = create_app(db_path=Path(":memory:"), llm=ForbiddenLLM())
    async with _lifespan_client(mem_app) as client:
        assert (await client.get("/api/health")).status_code == 200
        assert isinstance(mem_app.state.docker_runner, DockerSandboxRunner)
        default_runs_dir = resolve_default_db_path().expanduser().resolve().parent / "sandbox-runs"
        ephemeral_runs_dir = mem_app.state.docker_runner.config.run_base_dir
        assert ephemeral_runs_dir != default_runs_dir
        assert ephemeral_runs_dir.parent.exists()
    assert not ephemeral_runs_dir.parent.exists()

    # 2. Injected docker_runner has reap_orphans() called on startup and close() on shutdown.
    class _FakeDockerRunner:
        def __init__(self) -> None:
            self.reaped = 0
            self.closed = 0

        async def run(self, request: SandboxRequest) -> SandboxRunResult:
            _ = request
            return SandboxRunResult(status="ok", records=[], exit_code=0, duration_s=0.0)

        async def reap_orphans(self) -> ReapReport:
            self.reaped += 1
            return ReapReport(containers_removed=1, run_dirs_removed=2, docker_available=True)

        async def close(self) -> None:
            self.closed += 1

    fake_docker = _FakeDockerRunner()
    injected_docker_app = create_app(
        db_path=tmp_path / "injected_docker.db",
        docker_runner=fake_docker,
        llm=ForbiddenLLM(),
    )
    async with _lifespan_client(injected_docker_app) as client:
        assert (await client.get("/api/health")).status_code == 200
        assert fake_docker.reaped == 1
        assert fake_docker.closed == 0
        assert isinstance(injected_docker_app.state.sandbox_runner, DispatchingSandboxRunner)
        assert injected_docker_app.state.sandbox_runner.code_runner is fake_docker
    assert fake_docker.closed == 1

    # 3. Injected sandbox_runner bypasses default runner creation and closes on shutdown.
    custom_runner = _RecordingRunner(
        SandboxRunResult(status="ok", records=[], exit_code=0, duration_s=0.0)
    )
    injected_sandbox_app = create_app(
        db_path=tmp_path / "injected_sandbox.db",
        sandbox_runner=custom_runner,
        llm=ForbiddenLLM(),
    )
    async with _lifespan_client(injected_sandbox_app) as client:
        assert (await client.get("/api/health")).status_code == 200
        assert injected_sandbox_app.state.sandbox_runner is custom_runner
        assert injected_sandbox_app.state.docker_runner is None
        assert custom_runner.close_calls == 0
    assert custom_runner.close_calls == 1

    # 4. Passing both sandbox_runner and docker_runner is rejected.
    with pytest.raises(ValueError, match="sandbox_runner"):
        create_app(
            db_path=tmp_path / "conflict.db",
            sandbox_runner=custom_runner,
            docker_runner=fake_docker,
        )

    # 5. Startup continues even if reap_orphans raises unexpectedly.
    class _ExplodingReapRunner:
        def __init__(self) -> None:
            self.closed = 0

        async def run(self, request: SandboxRequest) -> SandboxRunResult:
            _ = request
            return SandboxRunResult(status="sandbox_unavailable", exit_code=-1, duration_s=0.0)

        async def reap_orphans(self) -> ReapReport:
            raise RuntimeError("unexpected daemon crash")

        async def close(self) -> None:
            self.closed += 1

    exploding = _ExplodingReapRunner()
    resilient_app = create_app(
        db_path=tmp_path / "resilient.db",
        docker_runner=exploding,
        llm=ForbiddenLLM(),
    )
    async with _lifespan_client(resilient_app) as client:
        assert (await client.get("/api/health")).status_code == 200
    assert exploding.closed == 1
