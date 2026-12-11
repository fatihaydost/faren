"""L1/L2 tests for M4b Task 8: API DTOs, cached /api/health browser status, and n3 shutdown."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from faren.api.app import create_app
from faren.api.dto import (
    ExploreCandidateSpecSummaryDTO,
    ExploreStartRequest,
    HealthResponse,
    SourceSummaryDTO,
)
from faren.api.sources_router import build_explore_session_dto
from faren.browser.config import BrowserRunnerConfig
from faren.browser.fetcher import BrowserFetcher, BrowserHealthInfo
from faren.fetch.dispatcher import AcquisitionDispatcher
from faren.fetch.http_fetcher import FetchedDocument
from faren.fetch.ssrf import FetchPolicy
from faren.records.models import Expectations, FieldDef, RecordSchema
from faren.sandbox.base import SandboxRequest, SandboxRunResult
from faren.sources.models import ExtractorCode, FetchPlan, SourceSpec
from faren.storage.repositories import ExploreSessionRow

T0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
_FAKE_IMAGE_ID = "sha256:" + ("b" * 64)


class _SpyBrowserFetcher:
    def __init__(self, events: list[str]) -> None:
        self._events = events
        self.health_checks = 0
        self.reap_calls = 0

    async def reap_orphans(self) -> list[str]:
        self.reap_calls += 1
        return []

    async def check_health_status(self, *, force: bool = False) -> BrowserHealthInfo:
        del force
        self.health_checks += 1
        return BrowserHealthInfo(available=True, sandbox_mode="sandboxed", image_id=_FAKE_IMAGE_ID)

    def get_health_status(self) -> BrowserHealthInfo:
        return BrowserHealthInfo(available=True, sandbox_mode="sandboxed", image_id=_FAKE_IMAGE_ID)

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        del plan
        return []

    async def aclose(self) -> None:
        self._events.append("browser_fetcher")


class _SpySandboxRunner:
    def __init__(self, events: list[str]) -> None:
        self._events = events

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        del request
        return SandboxRunResult(status="ok", records=[], logs=[], exit_code=0, duration_s=0.01)

    async def close(self) -> None:
        self._events.append("sandbox_runner")


def test_m4b_dtos_expose_fetch_tier_domain_changed_and_browser_health() -> None:
    req = ExploreStartRequest(
        name="SPA Grants",
        seed_url="https://grants.example.org/spa",
        fetch_tier="browser",
    )
    assert req.fetch_tier == "browser"

    health = HealthResponse(
        version="0.1.0",
        db_journal_mode="wal",
        schema_version="0007",
        browser_available=True,
        browser_sandbox_mode="no_sandbox_fallback",
    )
    assert health.browser_available is True
    assert health.browser_sandbox_mode == "no_sandbox_fallback"

    schema = RecordSchema(fields=[FieldDef(name="id", type="str", required=True)])
    cand_spec = SourceSpec(
        version=1,
        fetch_plan=FetchPlan(
            seed_urls=["https://api.otherdomain.org/grants.json"],
            tier="static_http",
        ),
        record_schema=schema,
        record_key=["id"],
        expectations=Expectations(min_records=1),
        extractor=ExtractorCode(source="def extract(reader, log):\n    return []\n"),
    )
    session_row = ExploreSessionRow(
        session_id="exp_01",
        source_id="src_01",
        state="awaiting_approval",
        seed_url="https://grants.example.org/spa",
        candidate_spec=cand_spec,
        created_at=T0,
        updated_at=T0,
    )
    dto = build_explore_session_dto(session_row)
    assert dto.candidate_spec is not None
    assert isinstance(dto.candidate_spec, ExploreCandidateSpecSummaryDTO)
    assert dto.candidate_spec.fetch_tier == "static_http"
    assert dto.candidate_spec.domain_changed is True
    assert dto.candidate_spec.candidate_seed_url == "https://api.otherdomain.org/grants.json"

    summary = SourceSummaryDTO(
        source_id="src_01",
        name="SPA",
        seed_url="https://grants.example.org/spa",
        fetch_tier="pdf",
        graduation_state="scripted",
        health_state="healthy",
        is_stale=False,
        baseline_established=True,
        consecutive_suspect_runs=0,
        active_record_count=5,
    )
    assert summary.fetch_tier == "pdf"


async def test_api_health_caches_browser_availability_zero_docker_calls_per_burst(
    tmp_path: Path,
) -> None:
    docker_inspect_calls = 0

    async def _fake_docker(argv: Sequence[str], timeout_s: float) -> tuple[int, str, str]:
        nonlocal docker_inspect_calls
        del timeout_s
        if len(argv) >= 3 and argv[1] == "image" and argv[2] == "inspect":
            docker_inspect_calls += 1
            return 0, _FAKE_IMAGE_ID + "\n", ""
        return 0, "", ""

    browser_fetcher = BrowserFetcher(
        config=BrowserRunnerConfig(
            run_base_dir=tmp_path / "browser-runs",
            expected_image_id=_FAKE_IMAGE_ID,
        ),
        policy=FetchPolicy(),
        docker_exec=_fake_docker,
        health_cache_ttl_s=60.0,
    )
    app = create_app(
        db_path=tmp_path / "health.db",
        sandbox_runner=_SpySandboxRunner([]),
        browser_fetcher=browser_fetcher,
    )
    async with app.router.lifespan_context(app):
        assert isinstance(app.state.fetcher, AcquisitionDispatcher)
        assert docker_inspect_calls == 1  # checked once at startup

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as ac:
            for _ in range(5):
                resp = await ac.get("/api/health")
                assert resp.status_code == 200
                body = resp.json()
                assert body["browser_available"] is True
                assert body["browser_sandbox_mode"] == "sandboxed"

        # D5 invariant: 5 burst /api/health calls made ZERO additional Docker subprocess calls!
        assert docker_inspect_calls == 1


async def test_app_shutdown_order_closes_browser_fetcher_before_sandbox_and_after_event_bus(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    spy_browser = _SpyBrowserFetcher(events)
    spy_sandbox = _SpySandboxRunner(events)

    app = create_app(
        db_path=tmp_path / "shutdown.db",
        sandbox_runner=spy_sandbox,
        browser_fetcher=spy_browser,
    )

    async with app.router.lifespan_context(app):
        orig_bus_close = app.state.event_bus.close_all
        orig_explore_close = app.state.explore_service.close
        orig_db_close = app.state.db.close

        def _wrap_bus_close() -> None:
            events.append("event_bus")
            orig_bus_close()

        async def _wrap_explore_close() -> None:
            events.append("explore_service")
            await orig_explore_close()

        async def _wrap_db_close() -> None:
            events.append("database")
            await orig_db_close()

        monkeypatch.setattr(app.state.event_bus, "close_all", _wrap_bus_close)
        monkeypatch.setattr(app.state.explore_service, "close", _wrap_explore_close)
        monkeypatch.setattr(app.state.db, "close", _wrap_db_close)

    # n3 strict shutdown order: ExploreService -> EventBus -> BrowserFetcher -> SandboxRunner -> DB
    assert events.index("explore_service") < events.index("event_bus")
    assert events.index("event_bus") < events.index("browser_fetcher")
    assert events.index("browser_fetcher") < events.index("sandbox_runner")
    assert events.index("sandbox_runner") < events.index("database")
    assert spy_browser.reap_calls == 1


def test_openapi_schema_includes_m4b_fields() -> None:
    app = create_app(db_path=Path(":memory:"))
    spec = app.openapi()
    schemas = spec["components"]["schemas"]
    assert "browser_available" in schemas["HealthResponse"]["properties"]
    assert "browser_sandbox_mode" in schemas["HealthResponse"]["properties"]
    assert "fetch_tier" in schemas["ExploreStartRequest"]["properties"]
    assert "fetch_tier" in schemas["SourceSummaryDTO"]["properties"]
    assert "domain_changed" in schemas["ExploreCandidateSpecSummaryDTO"]["properties"]
    assert "candidate_seed_url" in schemas["ExploreCandidateSpecSummaryDTO"]["properties"]
