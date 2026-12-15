"""TDD tests for M2c explore, approval, probation, replay, delete routes and DTOs (Task 7)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from faren.agent.canary import CanaryExtractionResponse
from faren.agent.models import (
    ExplorerActionEnvelope,
    FinishAction,
    ProposeSpecAction,
)
from faren.agent.service import ExploreService
from faren.api.app import create_app
from faren.api.dto import (
    CanaryDiffRowDTO,
    ExploreApproveRequest,
    ExploreApproveResponse,
    ExploreCandidateSpecSummaryDTO,
    ExploreRejectRequest,
    ExploreRejectResponse,
    ExploreSessionDTO,
    ExploreStartRequest,
    ExploreStartResponse,
    HealthResponse,
    LatestRunSummaryDTO,
    ProbationStatusResponse,
    ProbationVerificationDTO,
    ReExploreRequest,
    ReplayRequest,
    ReplayVerificationResponse,
    SourceDetailDTO,
    SourceSummaryDTO,
)
from faren.fetch.http_fetcher import FetchedDocument
from faren.llm.fake import FakeLLM
from faren.llm.models import ModelTarget, RouterConfig
from faren.llm.router import LLMRouter, RawLLMOutcome
from faren.radar.models import ChangeEvent
from faren.records.models import Expectations, Record, RecordSchema
from faren.sandbox.base import SandboxRequest, SandboxRunner, SandboxRunResult
from faren.sandbox.image_builder import (
    FAREN_SANDBOX_IMAGE_DIGEST_ENV,
    SANDBOX_IMAGE_ID_FILENAME,
    write_persisted_sandbox_image_id,
)
from faren.sources.builtin_extractors import build_fixture_announcements_spec
from faren.sources.models import ExtractorCode, FetchPlan, SourceSpec
from faren.sources.orchestrator import SourceRunOrchestrator
from faren.storage.repositories import (
    ChangeEventRepository,
    ExploreSessionRepository,
    ExploreSessionRow,
    ProbationVerificationRepository,
    ProbationVerificationRow,
    RecordRepository,
    RunRepository,
    RunRow,
    SnapshotRepository,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.testing.forbidden_llm import ForbiddenLLM

_JSON_WRITE_HEADERS: dict[str, str] = {
    "Origin": "http://localhost:5173",
    "Content-Type": "application/json",
}

_V1_HTML = (
    b"<html><body><main><section id='items'>"
    b"<article class='card' data-id='ITEM-1'><h3><a href='https://example.org/i/1'>"
    b"Robotics Fellowship Alpha</a></h3><span class='amt'>1500</span></article>"
    b"<article class='card' data-id='ITEM-2'><h3><a href='https://example.org/i/2'>"
    b"Climate Science Grant Beta</a></h3><span class='amt'>2000</span></article>"
    b"<article class='card' data-id='ITEM-3'><h3><a href='https://example.org/i/3'>"
    b"Quantum Systems Award Gamma</a></h3><span class='amt'>2500</span></article>"
    b"</section></main></body></html>"
)

_V1B_HTML = (
    b"<html><body><main><section id='items'>"
    b"<article class='card' data-id='ITEM-11'><h3><a href='https://example.org/i/11'>"
    b"Oceanic Telemetry Fellowship</a></h3><span class='amt'>1900</span></article>"
    b"<article class='card' data-id='ITEM-12'><h3><a href='https://example.org/i/12'>"
    b"Precision Agriculture Grant</a></h3><span class='amt'>2100</span></article>"
    b"<article class='card' data-id='ITEM-13'><h3><a href='https://example.org/i/13'>"
    b"Photonic Computing Award</a></h3><span class='amt'>2300</span></article>"
    b"</section></main></body></html>"
)

_V1_RECORDS: list[dict[str, Any]] = [
    {"id": "ITEM-1", "title": "Robotics Fellowship Alpha", "amount": 1500},
    {"id": "ITEM-2", "title": "Climate Science Grant Beta", "amount": 2000},
    {"id": "ITEM-3", "title": "Quantum Systems Award Gamma", "amount": 2500},
]

_V1B_RECORDS: list[dict[str, Any]] = [
    {"id": "ITEM-11", "title": "Oceanic Telemetry Fellowship", "amount": 1900},
    {"id": "ITEM-12", "title": "Precision Agriculture Grant", "amount": 2100},
    {"id": "ITEM-13", "title": "Photonic Computing Award", "amount": 2300},
]

_DYNAMIC_EXTRACTOR_CODE = """
from bs4 import BeautifulSoup

def extract(reader, log):
    doc = reader.bundle.documents[0]
    soup = BeautifulSoup(reader.read_text(doc), "lxml")
    items = []
    for card in soup.select("article.card"):
        items.append({
            "id": card.get("data-id", ""),
            "title": card.select_one("h3").get_text(strip=True),
            "amount": int(card.select_one(".amt").get_text(strip=True)),
        })
    log("info", f"extracted {len(items)} items")
    return items
""".strip()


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


def _make_schema(*, amount_type: str = "int") -> RecordSchema:
    return RecordSchema.model_validate(
        {
            "fields": [
                {"name": "id", "type": "str", "required": True, "track_changes": True},
                {
                    "name": "title",
                    "type": "str",
                    "required": True,
                    "track_changes": True,
                    "label": "Başlık",
                },
                {
                    "name": "amount",
                    "type": amount_type,
                    "required": True,
                    "track_changes": True,
                    "label": "Tutar",
                },
            ]
        }
    )


def _make_propose_json(
    *,
    schema: RecordSchema | None = None,
    record_key: list[str] | None = None,
    summary: str = "Extract scholarship cards dynamically",
) -> str:
    action = ProposeSpecAction(
        record_schema=schema or _make_schema(),
        record_key=record_key or ["id"],
        expectations=Expectations(min_records=2),
        extractor_code=_DYNAMIC_EXTRACTOR_CODE,
        summary=summary,
    )
    return ExplorerActionEnvelope(action).model_dump_json()


def _make_finish_json(reason: str = "Dry-run validated cleanly") -> str:
    return ExplorerActionEnvelope(FinishAction(reason=reason)).model_dump_json()


def _make_canary_json(records: list[dict[str, Any]]) -> str:
    return CanaryExtractionResponse(records=records).model_dump_json()


def _make_router(
    *,
    explorer_responses: list[RawLLMOutcome],
    canary_responses: list[RawLLMOutcome] | None = None,
) -> LLMRouter:
    explorer_target = ModelTarget(
        name="fake-explorer",
        provider="fake",
        model="fake/explorer-v1",
        api_key="sk-or-v1-fake-explorer-00000001",
    )
    canary_target = ModelTarget(
        name="fake-canary",
        provider="fake",
        model="fake/canary-v1",
        api_key="sk-or-v1-fake-canary-00000002",
    )
    config = RouterConfig(
        chains={"explorer": [explorer_target], "canary": [canary_target]},
        pass_backoff_s=0.0,
    )
    return LLMRouter(
        config,
        FakeLLM(
            responses={
                "fake-explorer": explorer_responses,
                "fake-canary": canary_responses or [],
            }
        ),
    )


class _StubFetcher:
    def __init__(
        self,
        *,
        html: bytes = _V1_HTML,
        started: asyncio.Event | None = None,
        gate: asyncio.Event | None = None,
    ) -> None:
        self.html = html
        self.started = started
        self.gate = gate
        self.calls: list[FetchPlan] = []

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        self.calls.append(plan)
        if self.started is not None:
            self.started.set()
        if self.gate is not None:
            await self.gate.wait()
        return [
            FetchedDocument(
                url=plan.seed_urls[0],
                status_code=200,
                content_type="text/html; charset=utf-8",
                raw_bytes=self.html,
                sha256=hashlib.sha256(self.html).hexdigest(),
            )
        ]


class _StubCodeSandboxRunner(SandboxRunner):
    def __init__(
        self,
        records_fn: Callable[[SandboxRequest], list[dict[str, Any]]] | None = None,
    ) -> None:
        self._records_fn = records_fn
        self.requests: list[SandboxRequest] = []

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        self.requests.append(request)
        records = (
            self._records_fn(request)
            if self._records_fn is not None
            else [dict(row) for row in _V1_RECORDS]
        )
        return SandboxRunResult(
            status="ok",
            records=records,
            logs=[],
            exit_code=0,
            oom_killed=False,
            duration_s=0.02,
            stderr_tail="",
        )


def _wire_stub_services(
    app: FastAPI,
    *,
    fetcher: _StubFetcher,
    sandbox_runner: SandboxRunner,
    llm: Any,
) -> None:
    orchestrator = SourceRunOrchestrator(
        db=app.state.db,
        fetcher=fetcher,
        snapshot_store=app.state.snapshot_store,
        sandbox_runner=sandbox_runner,
        event_publisher=app.state.event_bus,
        llm=llm,
    )
    explore_service = ExploreService(
        db=app.state.db,
        fetcher=fetcher,
        snapshot_store=app.state.snapshot_store,
        sandbox_runner=sandbox_runner,
        orchestrator=orchestrator,
        fetch_policy=app.state.fetch_policy,
        event_publisher=app.state.event_bus,
        llm=llm,
    )
    app.state.fetcher = fetcher
    app.state.sandbox_runner = sandbox_runner
    app.state.llm = llm
    app.state.llm_configured = llm is not None and not isinstance(llm, ForbiddenLLM)
    app.state.orchestrator = orchestrator
    app.state.explore_service = explore_service


def test_m2c_dtos_validate_contracts_and_reject_bools_and_extras() -> None:
    """All M2c DTOs are frozen, forbid extras, reject bools on ints, and allow nullable specs."""
    now = datetime(2026, 12, 10, 18, 0, 0, tzinfo=UTC)

    health = HealthResponse(
        version="0.1.0",
        db_journal_mode="wal",
        schema_version="0004_graduation_explorer.sql",
        sandbox_image_pin_source="file",
        llm_configured=True,
    )
    assert health.sandbox_image_pin_source == "file"
    assert health.llm_configured is True

    summary = LatestRunSummaryDTO(
        new_count=2,
        changed_count=3,
        gone_count=1,
        total_events=6,
    )
    assert summary.total_events == 6
    with pytest.raises(ValidationError):
        LatestRunSummaryDTO.model_validate({**summary.model_dump(), "new_count": True})
    with pytest.raises(ValidationError):
        LatestRunSummaryDTO.model_validate({**summary.model_dump(), "extra": 1})
    with pytest.raises(ValidationError):
        LatestRunSummaryDTO.model_validate({**summary.model_dump(), "bulk_summary": False})
    with pytest.raises(ValidationError):
        LatestRunSummaryDTO(new_count=2, changed_count=3, gone_count=1, total_events=5)

    diff_row = CanaryDiffRowDTO(
        key="ITEM-1",
        field="amount",
        canary_value=1500,
        extractor_value=1200,
        status="mismatch",
    )
    pv = ProbationVerificationDTO(
        verification_id="pv_1",
        source_id="src_1",
        spec_version=1,
        run_id=None,
        bundle_id=None,
        record_set_fingerprint="abc123",
        outcome="failed",
        overlap_score=0.25,
        grounded_canary_count=4,
        canary_model="fake/canary",
        used_distinct_model=True,
        llm_calls=2,
        total_tokens=900,
        diff_table=[diff_row],
        detail="canary_mismatch: low overlap",
        created_at=now,
    )
    assert pv.bundle_id is None
    assert pv.diff_table == [diff_row]
    pv_null_diff = ProbationVerificationDTO.model_validate({**pv.model_dump(), "diff_table": None})
    assert pv_null_diff.diff_table == []
    with pytest.raises(ValidationError):
        ProbationVerificationDTO.model_validate({**pv.model_dump(), "llm_calls": True})

    # Nullable active_spec_version & extractor_kind on SourceSummaryDTO / SourceDetailDTO.
    exploring_summary = SourceSummaryDTO(
        source_id="src_new",
        name="New Draft",
        seed_url="https://example.org/grants",
        active_spec_version=None,
        extractor_kind=None,
        graduation_state="exploring",
        health_state="healthy",
        is_stale=False,
        baseline_established=False,
        consecutive_suspect_runs=0,
        active_record_count=0,
        probation_verified_runs=0,
        probation_required_runs=2,
        latest_explore_state="running",
    )
    exploring_detail = SourceDetailDTO(
        **exploring_summary.model_dump(),
        record_schema=None,
        record_key=[],
        schema_locked=False,
        latest_run_summary=None,
        latest_probation_failure=None,
    )
    assert exploring_detail.active_spec_version is None
    assert exploring_detail.extractor_kind is None
    assert exploring_detail.record_schema is None
    assert exploring_detail.record_key == []
    with pytest.raises(ValidationError):
        SourceSummaryDTO.model_validate(
            {**exploring_summary.model_dump(), "probation_verified_runs": True}
        )

    candidate = ExploreCandidateSpecSummaryDTO(
        version=1,
        record_schema=_make_schema(),
        record_key=["id"],
        expectations=Expectations(min_records=2),
        extractor_kind="code",
        summary="Extracts cards",
    )
    # Important #3 & Minor: reject raw code/extractor extras, >500-char summary, & invalid keys.
    with pytest.raises(ValidationError):
        ExploreCandidateSpecSummaryDTO.model_validate(
            {**candidate.model_dump(), "source": "def extract(reader, log): return []"}
        )
    with pytest.raises(ValidationError):
        ExploreCandidateSpecSummaryDTO.model_validate(
            {**candidate.model_dump(), "extractor": {"kind": "code", "source": "pass"}}
        )
    with pytest.raises(ValidationError):
        ExploreCandidateSpecSummaryDTO.model_validate(
            {**candidate.model_dump(), "summary": "x" * 501}
        )
    with pytest.raises(ValidationError):
        ExploreCandidateSpecSummaryDTO.model_validate(
            {**candidate.model_dump(), "record_key": ["missing_field"]}
        )
    optional_field_schema = RecordSchema.model_validate(
        {
            "fields": [
                {"name": "id", "type": "str", "required": False, "track_changes": True},
                {"name": "score", "type": "float", "required": True, "track_changes": True},
                {"name": "flag", "type": "bool", "required": True, "track_changes": True},
            ]
        }
    )
    for bad_key in (["id"], ["score"], ["flag"]):
        with pytest.raises(ValidationError):
            ExploreCandidateSpecSummaryDTO(
                version=1,
                record_schema=optional_field_schema,
                record_key=bad_key,
                expectations=Expectations(min_records=1),
                extractor_kind="code",
            )
    session = ExploreSessionDTO(
        session_id="exp_1",
        source_id="src_new",
        state="awaiting_approval",
        goal="Track grants",
        candidate_spec=candidate,
        preview_records=_V1_RECORDS,
        preview_record_count=3,
        explorer_model="fake/explorer-v1",
        turns_used=2,
        total_tokens=400,
        started_at=now,
        finished_at=now,
        updated_at=now,
    )
    assert session.candidate_spec is not None
    assert session.candidate_spec.extractor_kind == "code"
    with pytest.raises(ValidationError):
        ExploreSessionDTO.model_validate({**session.model_dump(), "turns_used": False})

    # Request DTO strictness.
    assert ExploreApproveRequest() == ExploreApproveRequest.model_validate({})
    with pytest.raises(ValidationError):
        ExploreApproveRequest.model_validate({"unexpected": True})
    with pytest.raises(ValidationError):
        ExploreStartRequest(name="   ", seed_url="https://example.org")
    with pytest.raises(ValidationError):
        ReplayRequest(bundle_id="   ")
    assert ExploreRejectRequest().retry is False
    assert ReExploreRequest().confirm_schema_reset is False
    assert (
        ExploreStartResponse(source=exploring_summary, session=session).session.session_id
        == "exp_1"
    )
    assert (
        ExploreApproveResponse(source=exploring_detail, session=session).source.source_id
        == "src_new"
    )
    assert ExploreRejectResponse(rejected_session=session, next_session=None).next_session is None
    assert (
        ReplayVerificationResponse(
            source_id="src_new",
            bundle_id="bnd_1",
            spec_version=1,
            outcome="verified",
            probation_verified_runs=1,
            probation_required_runs=2,
            graduation_state="probation",
            overlap_score=1.0,
            grounded_canary_count=3,
            llm_calls=1,
            total_tokens=300,
            detail="ok",
        ).outcome
        == "verified"
    )
    assert (
        ProbationStatusResponse(
            source_id="src_new",
            active_spec_version=1,
            graduation_state="probation",
            probation_verified_runs=1,
            probation_required_runs=2,
            verifications=[pv],
            latest_failure=pv,
        ).latest_failure
        == pv
    )


async def test_write_guard_enforced_on_all_m2c_mutating_routes(tmp_path: Path) -> None:
    """ALL M2c POST/DELETE routes enforce loopback Host, Origin allowlist, and JSON Content-Type."""
    app = create_app(db_path=tmp_path / "guard.db")
    mutating_cases: list[tuple[str, str, bytes]] = [
        (
            "POST",
            "/api/sources/explore",
            b'{"name":"Test","seed_url":"https://example.org/list"}',
        ),
        ("POST", "/api/explore-sessions/exp_missing/approve", b"{}"),
        ("POST", "/api/explore-sessions/exp_missing/reject", b'{"retry":false}'),
        ("POST", "/api/sources/src_missing/re-explore", b'{"confirm_schema_reset":false}'),
        ("POST", "/api/sources/src_missing/replay", b'{"bundle_id":"bnd_missing"}'),
        ("DELETE", "/api/sources/src_missing", b""),
    ]

    async with _lifespan_client(app) as client:
        for method, path, body in mutating_cases:
            # 0. Spoofed Host header (even with valid Origin + JSON Content-Type) -> 403
            for bad_host in ("evil.example", "localhost.evil.com:8000"):
                spoofed_host = await client.request(
                    method,
                    path,
                    headers={
                        "Host": bad_host,
                        "Origin": "http://localhost:5173",
                        "Content-Type": "application/json",
                    },
                    content=body,
                )
                assert spoofed_host.status_code == 403, f"{method} {path} spoofed Host {bad_host!r}"
                assert not any(
                    k.lower().startswith("access-control-allow-") for k in spoofed_host.headers
                )

            # 1. Missing Origin (even with Sec-Fetch-Site: same-site + JSON) -> 403
            no_origin = await client.request(
                method,
                path,
                headers={
                    "Sec-Fetch-Site": "same-site",
                    "Content-Type": "application/json",
                },
                content=body,
            )
            assert no_origin.status_code == 403, f"{method} {path} missing Origin"
            assert not any(k.lower().startswith("access-control-allow-") for k in no_origin.headers)

            # 2. Foreign Origin -> 403
            foreign_origin = await client.request(
                method,
                path,
                headers={
                    "Origin": "http://evil.example",
                    "Content-Type": "application/json",
                },
                content=body,
            )
            assert foreign_origin.status_code == 403, f"{method} {path} foreign Origin"

            # 3. Valid Origin + cross-site Sec-Fetch-Site -> 403
            cross_site = await client.request(
                method,
                path,
                headers={
                    "Origin": "http://localhost:5173",
                    "Sec-Fetch-Site": "cross-site",
                    "Content-Type": "application/json",
                },
                content=body,
            )
            assert cross_site.status_code == 403, f"{method} {path} cross-site"

            # 4. Valid Origin + missing Content-Type -> 415
            missing_ct = await client.request(
                method,
                path,
                headers={"Origin": "http://localhost:5173"},
                content=body,
            )
            assert missing_ct.status_code == 415, f"{method} {path} missing Content-Type"
            assert missing_ct.headers["content-type"].startswith("application/json")

            # 5. Valid Origin + non-JSON Content-Type -> 415
            bad_ct = await client.request(
                method,
                path,
                headers={
                    "Origin": "http://localhost:5173",
                    "Content-Type": "text/plain",
                },
                content=body,
            )
            assert bad_ct.status_code == 415, f"{method} {path} text/plain"

            # 6. Valid Origin + application/json passes guard (reaches handler, not 403/415)
            passed = await client.request(
                method,
                path,
                headers=_JSON_WRITE_HEADERS,
                content=body,
            )
            assert passed.status_code not in (403, 415), (
                f"{method} {path} rejected despite valid headers: {passed.status_code}"
            )


async def test_exploring_source_blocks_run_and_replay_with_409_and_foreign_bundle_404(
    tmp_path: Path,
) -> None:
    """C2 + C5: /run & /replay return 409 in exploring; /replay returns 404 on foreign bundle."""
    app = create_app(db_path=tmp_path / "guards_c2_c5.db", llm=ForbiddenLLM())
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)

    async with _lifespan_client(app) as client:
        store = app.state.snapshot_store
        spec_a = build_fixture_announcements_spec("https://example.org/a")
        spec_b = build_fixture_announcements_spec("https://example.org/b")

        bundle_a = store.save_bundle(
            "src_prob",
            [
                FetchedDocument(
                    url="https://example.org/a",
                    status_code=200,
                    content_type="text/html; charset=utf-8",
                    raw_bytes=_V1_HTML,
                    sha256=hashlib.sha256(_V1_HTML).hexdigest(),
                )
            ],
            fetched_at=now,
        )
        bundle_other = store.save_bundle(
            "src_scripted",
            [
                FetchedDocument(
                    url="https://example.org/b",
                    status_code=200,
                    content_type="text/html; charset=utf-8",
                    raw_bytes=_V1B_HTML,
                    sha256=hashlib.sha256(_V1B_HTML).hexdigest(),
                )
            ],
            fetched_at=now,
        )

        def _seed(conn: sqlite3.Connection) -> None:
            # 1) Brand-new exploring source (active_spec_version=None)
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_exp_new",
                    name="Exploring Draft",
                    seed_url="https://example.org/new",
                    active_spec_version=None,
                    graduation_state="exploring",
                    created_at=now,
                    updated_at=now,
                ),
            )
            # 2) Returned-to-exploring source (active_spec_version=1, schema_locked=True)
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_exp_locked",
                    name="Exploring Locked",
                    seed_url="https://example.org/a",
                    active_spec_version=1,
                    graduation_state="exploring",
                    schema_locked=True,
                    created_at=now,
                    updated_at=now,
                ),
            )
            SourceSpecRepository.insert(conn, "src_exp_locked", spec_a, created_at=now)
            # 3) Probation source
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_prob",
                    name="Probation Source",
                    seed_url="https://example.org/a",
                    active_spec_version=1,
                    graduation_state="probation",
                    schema_locked=True,
                    created_at=now,
                    updated_at=now,
                ),
            )
            SourceSpecRepository.insert(conn, "src_prob", spec_a, created_at=now)
            SnapshotRepository.insert(conn, bundle_a, pinned=True)
            # 4) Scripted source
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_scripted",
                    name="Scripted Source",
                    seed_url="https://example.org/b",
                    active_spec_version=1,
                    graduation_state="scripted",
                    schema_locked=True,
                    created_at=now,
                    updated_at=now,
                ),
            )
            SourceSpecRepository.insert(conn, "src_scripted", spec_b, created_at=now)
            SnapshotRepository.insert(conn, bundle_other, pinned=True)

        await app.state.db.run(_seed)

        # C5: Both exploring sources reject /run and /replay with 409 Conflict.
        for exp_id in ("src_exp_new", "src_exp_locked"):
            run_resp = await client.post(
                f"/api/sources/{exp_id}/run",
                headers=_JSON_WRITE_HEADERS,
                content=b"{}",
            )
            assert run_resp.status_code == 409, f"/run on {exp_id} should be 409"

            replay_resp = await client.post(
                f"/api/sources/{exp_id}/replay",
                headers=_JSON_WRITE_HEADERS,
                json={"bundle_id": bundle_a.bundle_id},
            )
            assert replay_resp.status_code == 409, f"/replay on {exp_id} should be 409"

        # C2: Scripted source also rejects /replay with 409 Conflict (probation required).
        scripted_replay = await client.post(
            "/api/sources/src_scripted/replay",
            headers=_JSON_WRITE_HEADERS,
            json={"bundle_id": bundle_other.bundle_id},
        )
        assert scripted_replay.status_code == 409

        # C2: Probation source rejects unknown source, missing bundle, and foreign bundle with 404.
        unknown_src_replay = await client.post(
            "/api/sources/src_unknown/replay",
            headers=_JSON_WRITE_HEADERS,
            json={"bundle_id": bundle_a.bundle_id},
        )
        assert unknown_src_replay.status_code == 404

        missing_bnd_replay = await client.post(
            "/api/sources/src_prob/replay",
            headers=_JSON_WRITE_HEADERS,
            json={"bundle_id": "bnd_does_not_exist"},
        )
        assert missing_bnd_replay.status_code == 404

        foreign_bnd_replay = await client.post(
            "/api/sources/src_prob/replay",
            headers=_JSON_WRITE_HEADERS,
            json={"bundle_id": bundle_other.bundle_id},
        )
        assert foreign_bnd_replay.status_code == 404

        # Busy source lock -> 409 Conflict on /replay.
        lock = app.state.orchestrator.get_source_lock("src_prob")
        async with lock:
            busy_replay = await client.post(
                "/api/sources/src_prob/replay",
                headers=_JSON_WRITE_HEADERS,
                json={"bundle_id": bundle_a.bundle_id},
            )
            assert busy_replay.status_code == 409


async def test_end_to_end_http_explore_approve_replay_to_scripted(tmp_path: Path) -> None:
    """Full HTTP lifecycle: explore (202) -> awaiting -> approve -> replay v1/v1/v1b -> scripted."""
    app = create_app(db_path=tmp_path / "e2e_lifecycle.db")

    async with _lifespan_client(app) as client:
        # Unconfigured LLM -> 503 on POST /api/sources/explore (D3).
        no_llm_resp = await client.post(
            "/api/sources/explore",
            headers=_JSON_WRITE_HEADERS,
            json={"name": "No LLM", "seed_url": "https://example.org/grants"},
        )
        assert no_llm_resp.status_code == 503

        # Wire deterministic stub fetcher, sandbox, and Explorer + Canary FakeLLM router.
        fetcher = _StubFetcher(html=_V1_HTML)
        bundle_records: dict[str, list[dict[str, Any]]] = {}

        def _extract_for_request(req: SandboxRequest) -> list[dict[str, Any]]:
            return [dict(r) for r in bundle_records.get(req.snapshot.bundle_id, _V1_RECORDS)]

        sandbox = _StubCodeSandboxRunner(_extract_for_request)
        router = _make_router(
            explorer_responses=[
                RawLLMOutcome(
                    text=_make_propose_json(),
                    prompt_tokens=200,
                    completion_tokens=150,
                    total_tokens=350,
                ),
                RawLLMOutcome(
                    text=_make_finish_json(),
                    prompt_tokens=100,
                    completion_tokens=40,
                    total_tokens=140,
                ),
            ],
            canary_responses=[
                RawLLMOutcome(
                    text=_make_canary_json(_V1_RECORDS),
                    prompt_tokens=120,
                    completion_tokens=80,
                    total_tokens=200,
                ),
                RawLLMOutcome(
                    text=_make_canary_json(_V1B_RECORDS),
                    prompt_tokens=130,
                    completion_tokens=85,
                    total_tokens=215,
                ),
            ],
        )
        _wire_stub_services(app, fetcher=fetcher, sandbox_runner=sandbox, llm=router)

        # Sync validation rejection (literal-IP SSRF & bad scheme & userinfo) -> 422.
        for bad_url in (
            "http://127.0.0.1:9999/internal",
            "ftp://example.org/list",
            "https://user:pass@example.org/list",
        ):
            bad_resp = await client.post(
                "/api/sources/explore",
                headers=_JSON_WRITE_HEADERS,
                json={"name": "Invalid", "seed_url": bad_url},
            )
            assert bad_resp.status_code == 422, f"Expected 422 for {bad_url}"

        # 1. POST /api/sources/explore -> 202 Accepted
        start_resp = await client.post(
            "/api/sources/explore",
            headers=_JSON_WRITE_HEADERS,
            json={
                "name": "Scholarship Portal",
                "seed_url": "https://example.org/grants",
                "goal": "Track scholarship titles and amounts",
            },
        )
        assert start_resp.status_code == 202
        started = ExploreStartResponse.model_validate(start_resp.json())
        source_id = started.source.source_id
        session_id = started.session.session_id
        assert started.source.active_spec_version is None
        assert started.source.extractor_kind is None
        assert started.source.graduation_state == "exploring"
        assert started.source.latest_explore_state == "running"
        assert started.session.state == "running"
        assert started.session.goal == "Track scholarship titles and amounts"

        # 2. Wait for background exploration to reach awaiting_approval, inspect both GET routes.
        await app.state.explore_service.wait_for_session(session_id, timeout_s=5.0)

        by_src_resp = await client.get(f"/api/sources/{source_id}/explore-session")
        assert by_src_resp.status_code == 200
        sess_by_src = ExploreSessionDTO.model_validate(by_src_resp.json())

        by_id_resp = await client.get(f"/api/explore-sessions/{session_id}")
        assert by_id_resp.status_code == 200
        sess_by_id = ExploreSessionDTO.model_validate(by_id_resp.json())
        assert sess_by_src == sess_by_id
        assert sess_by_src.state == "awaiting_approval"
        assert sess_by_src.snapshot_bundle_id is not None
        assert sess_by_src.candidate_spec is not None
        assert sess_by_src.candidate_spec.version == 1
        assert sess_by_src.candidate_spec.extractor_kind == "code"
        assert sess_by_src.candidate_spec.record_key == ["id"]
        assert "source" not in by_id_resp.json()["candidate_spec"]
        assert "extractor" not in by_id_resp.json()["candidate_spec"]
        for raw_body in (by_src_resp.text, by_id_resp.text):
            assert _DYNAMIC_EXTRACTOR_CODE not in raw_body
            assert "def extract(" not in raw_body
            assert "article.card" not in raw_body
        assert sess_by_src.preview_record_count == 3
        assert len(sess_by_src.preview_records) == 3
        assert sess_by_src.turns_used == 2
        assert sess_by_src.total_tokens == 490
        v1_bundle_id = sess_by_src.snapshot_bundle_id

        # 404 checks on explore-session GET routes.
        assert (await client.get("/api/sources/src_missing/explore-session")).status_code == 404
        assert (await client.get("/api/explore-sessions/exp_missing")).status_code == 404

        # 3. POST /api/explore-sessions/{session_id}/approve -> 200 OK
        # Extra field rejected with 422.
        bad_approve = await client.post(
            f"/api/explore-sessions/{session_id}/approve",
            headers=_JSON_WRITE_HEADERS,
            json={"unexpected": True},
        )
        assert bad_approve.status_code == 422

        # Unknown untracked field -> 422 and the session stays awaiting approval.
        unknown_field_approve = await client.post(
            f"/api/explore-sessions/{session_id}/approve",
            headers=_JSON_WRITE_HEADERS,
            json={"untracked_fields": ["not_a_field"]},
        )
        assert unknown_field_approve.status_code == 422
        still_waiting = await client.get(f"/api/explore-sessions/{session_id}")
        assert still_waiting.json()["state"] == "awaiting_approval"

        approve_resp = await client.post(
            f"/api/explore-sessions/{session_id}/approve",
            headers=_JSON_WRITE_HEADERS,
            json={"untracked_fields": ["amount"]},
        )
        assert approve_resp.status_code == 200
        tracked_by_name = {
            field["name"]: field["track_changes"]
            for field in approve_resp.json()["source"]["record_schema"]["fields"]
        }
        assert tracked_by_name["amount"] is False
        assert tracked_by_name["title"] is True
        approved = ExploreApproveResponse.model_validate(approve_resp.json())
        assert approved.session.state == "approved"
        assert approved.source.source_id == source_id
        assert approved.source.active_spec_version == 1
        assert approved.source.extractor_kind == "code"
        assert approved.source.graduation_state == "probation"
        assert approved.source.probation_verified_runs == 0
        assert approved.source.probation_required_runs == 2
        assert approved.source.schema_locked is True
        assert approved.source.record_schema is not None
        assert approved.source.record_key == ["id"]
        assert approved.source.latest_explore_state == "approved"

        # Double-approve returns 409 Conflict.
        double_approve = await client.post(
            f"/api/explore-sessions/{session_id}/approve",
            headers=_JSON_WRITE_HEADERS,
            content=b"{}",
        )
        assert double_approve.status_code == 409

        # Save a second distinct v1b snapshot for the same source.
        v1b_bundle = app.state.snapshot_store.save_bundle(
            source_id,
            [
                FetchedDocument(
                    url="https://example.org/grants",
                    status_code=200,
                    content_type="text/html; charset=utf-8",
                    raw_bytes=_V1B_HTML,
                    sha256=hashlib.sha256(_V1B_HTML).hexdigest(),
                )
            ],
            fetched_at=datetime.now(UTC) + timedelta(seconds=1),
        )
        await app.state.db.run(lambda conn: SnapshotRepository.insert(conn, v1b_bundle))
        bundle_records[v1_bundle_id] = _V1_RECORDS
        bundle_records[v1b_bundle.bundle_id] = _V1B_RECORDS

        # 4. Replay v1 -> verified (1/2, still probation)
        r1 = await client.post(
            f"/api/sources/{source_id}/replay",
            headers=_JSON_WRITE_HEADERS,
            json={"bundle_id": v1_bundle_id},
        )
        assert r1.status_code == 200
        replay1 = ReplayVerificationResponse.model_validate(r1.json())
        assert replay1.source_id == source_id
        assert replay1.bundle_id == v1_bundle_id
        assert replay1.spec_version == 1
        assert replay1.outcome == "verified"
        assert replay1.probation_verified_runs == 1
        assert replay1.probation_required_runs == 2
        assert replay1.graduation_state == "probation"
        assert replay1.overlap_score is not None and replay1.overlap_score >= 0.6
        assert replay1.grounded_canary_count == 3
        assert replay1.llm_calls == 1
        assert replay1.total_tokens == 200

        # 5. Repeat v1 -> unchanged_skipped (0 LLM calls, stays 1/2)
        r_dup = await client.post(
            f"/api/sources/{source_id}/replay",
            headers=_JSON_WRITE_HEADERS,
            json={"bundle_id": v1_bundle_id},
        )
        assert r_dup.status_code == 200
        replay_dup = ReplayVerificationResponse.model_validate(r_dup.json())
        assert replay_dup.outcome == "unchanged_skipped"
        assert replay_dup.llm_calls == 0
        assert replay_dup.total_tokens == 0
        assert replay_dup.probation_verified_runs == 1
        assert replay_dup.graduation_state == "probation"

        # 6. Replay v1b -> verified (2/2 -> scripted!)
        r2 = await client.post(
            f"/api/sources/{source_id}/replay",
            headers=_JSON_WRITE_HEADERS,
            json={"bundle_id": v1b_bundle.bundle_id},
        )
        assert r2.status_code == 200
        replay2 = ReplayVerificationResponse.model_validate(r2.json())
        assert replay2.outcome == "verified"
        assert replay2.probation_verified_runs == 2
        assert replay2.probation_required_runs == 2
        assert replay2.graduation_state == "scripted"
        assert replay2.llm_calls == 1
        assert replay2.total_tokens == 215

        # 7. Verify replay was strictly verification-only: zero records/events/runs/last_run_at!
        def _inspect_untouched(conn: sqlite3.Connection) -> tuple[int, int, int, SourceRow | None]:
            rec_count = RecordRepository.list_paginated(conn, source_id, status="all").total_count
            evt_count = ChangeEventRepository.count_by_source(conn, source_id)
            run_count = len(RunRepository.list_for_source(conn, source_id))
            src = SourceRepository.get(conn, source_id)
            return rec_count, evt_count, run_count, src

        rec_count, evt_count, run_count, final_src = await app.state.db.run(_inspect_untouched)
        assert rec_count == 0
        assert evt_count == 0
        assert run_count == 0
        assert final_src is not None
        assert final_src.last_run_at is None
        assert final_src.baseline_established is False
        assert final_src.health_state == "healthy"
        assert final_src.graduation_state == "scripted"

        # 8. GET /api/sources/{id}/probation & read-only PRAGMA query_only=ON verification
        await app.state.db.run(lambda conn: conn.execute("PRAGMA query_only=ON;"))
        prob_resp = await client.get(f"/api/sources/{source_id}/probation")
        assert prob_resp.status_code == 200
        prob_status = ProbationStatusResponse.model_validate(prob_resp.json())
        assert prob_status.source_id == source_id
        assert prob_status.active_spec_version == 1
        assert prob_status.graduation_state == "scripted"
        assert prob_status.probation_verified_runs == 2
        assert prob_status.probation_required_runs == 2
        assert len(prob_status.verifications) == 3
        assert prob_status.latest_failure is None

        assert (await client.get(f"/api/sources/{source_id}/explore-session")).status_code == 200
        assert (await client.get(f"/api/explore-sessions/{session_id}")).status_code == 200
        assert (await client.get("/api/sources/src_missing/probation")).status_code == 404


async def test_reject_reexplore_and_delete_unapproved_source_routes(tmp_path: Path) -> None:
    """Covers /reject (retry=True/False), /re-explore (schema lock vs reset), and DELETE rules."""
    app = create_app(db_path=tmp_path / "reject_reexplore_delete.db")

    async with _lifespan_client(app) as client:
        # 1. Start gated explore -> verify concurrent explore returns 409 & DELETE running -> 409.
        started_evt = asyncio.Event()
        release_evt = asyncio.Event()
        fetcher = _StubFetcher(html=_V1_HTML, started=started_evt, gate=release_evt)
        sandbox = _StubCodeSandboxRunner()
        router = _make_router(
            explorer_responses=[
                # Session 1
                RawLLMOutcome(
                    text=_make_propose_json(),
                    prompt_tokens=100,
                    completion_tokens=50,
                    total_tokens=150,
                ),
                RawLLMOutcome(
                    text=_make_finish_json(),
                    prompt_tokens=50,
                    completion_tokens=20,
                    total_tokens=70,
                ),
                # Session 2 (reject + retry=True)
                RawLLMOutcome(
                    text=_make_propose_json(),
                    prompt_tokens=100,
                    completion_tokens=50,
                    total_tokens=150,
                ),
                RawLLMOutcome(
                    text=_make_finish_json(),
                    prompt_tokens=50,
                    completion_tokens=20,
                    total_tokens=70,
                ),
                # Session 3 (approved draft source)
                RawLLMOutcome(
                    text=_make_propose_json(),
                    prompt_tokens=100,
                    completion_tokens=50,
                    total_tokens=150,
                ),
                RawLLMOutcome(
                    text=_make_finish_json(),
                    prompt_tokens=50,
                    completion_tokens=20,
                    total_tokens=70,
                ),
                # Session 4 (re-explore keeping schema lock)
                RawLLMOutcome(
                    text=_make_propose_json(),
                    prompt_tokens=100,
                    completion_tokens=50,
                    total_tokens=150,
                ),
                RawLLMOutcome(
                    text=_make_finish_json(),
                    prompt_tokens=50,
                    completion_tokens=20,
                    total_tokens=70,
                ),
                # Session 5 (re-explore with confirm_schema_reset=True and new field type)
                RawLLMOutcome(
                    text=_make_propose_json(schema=_make_schema(amount_type="str")),
                    prompt_tokens=100,
                    completion_tokens=50,
                    total_tokens=150,
                ),
                RawLLMOutcome(
                    text=_make_finish_json(),
                    prompt_tokens=50,
                    completion_tokens=20,
                    total_tokens=70,
                ),
            ],
        )
        _wire_stub_services(app, fetcher=fetcher, sandbox_runner=sandbox, llm=router)

        resp_a = await client.post(
            "/api/sources/explore",
            headers=_JSON_WRITE_HEADERS,
            json={"name": "Draft A", "seed_url": "https://example.org/a"},
        )
        assert resp_a.status_code == 202
        start_a = ExploreStartResponse.model_validate(resp_a.json())
        src_a = start_a.source.source_id
        sess_a1 = start_a.session.session_id
        await asyncio.wait_for(started_evt.wait(), timeout=2.0)

        # Global concurrency guard: second explore returns 409 Conflict.
        conflict_resp = await client.post(
            "/api/sources/explore",
            headers=_JSON_WRITE_HEADERS,
            json={"name": "Draft Concurrent", "seed_url": "https://example.org/b"},
        )
        assert conflict_resp.status_code == 409

        # DELETE while explore session is running -> 409 Conflict.
        del_running = await client.delete(
            f"/api/sources/{src_a}",
            headers=_JSON_WRITE_HEADERS,
        )
        assert del_running.status_code == 409

        # Release fetcher so session 1 finishes to awaiting_approval.
        release_evt.set()
        fetcher.started = None
        fetcher.gate = None
        await app.state.explore_service.wait_for_session(sess_a1, timeout_s=5.0)

        # 2. Reject with retry=True -> returns rejected_session + running next_session.
        rej_retry_resp = await client.post(
            f"/api/explore-sessions/{sess_a1}/reject",
            headers=_JSON_WRITE_HEADERS,
            json={"feedback_note": "Include exact stipend", "retry": True},
        )
        assert rej_retry_resp.status_code == 200
        rej_retry = ExploreRejectResponse.model_validate(rej_retry_resp.json())
        assert rej_retry.rejected_session.state == "rejected"
        assert rej_retry.rejected_session.feedback_note == "Include exact stipend"
        assert rej_retry.next_session is not None
        assert rej_retry.next_session.state == "running"
        assert rej_retry.next_session.feedback_note == "Include exact stipend"

        sess_a2 = rej_retry.next_session.session_id
        await app.state.explore_service.wait_for_session(sess_a2, timeout_s=5.0)
        sess_a2_row = ExploreSessionDTO.model_validate(
            (await client.get(f"/api/explore-sessions/{sess_a2}")).json()
        )
        assert sess_a2_row.snapshot_bundle_id is not None
        snap_dir = app.state.snapshot_store.base_dir / src_a
        assert snap_dir.exists()

        # 3. Reject with retry=False -> next_session is None.
        rej_stop_resp = await client.post(
            f"/api/explore-sessions/{sess_a2}/reject",
            headers=_JSON_WRITE_HEADERS,
            json={"retry": False},
        )
        assert rej_stop_resp.status_code == 200
        rej_stop = ExploreRejectResponse.model_validate(rej_stop_resp.json())
        assert rej_stop.rejected_session.state == "rejected"
        assert rej_stop.next_session is None

        # Rejecting an already-rejected session -> 409.
        rej_again = await client.post(
            f"/api/explore-sessions/{sess_a2}/reject",
            headers=_JSON_WRITE_HEADERS,
            json={"retry": False},
        )
        assert rej_again.status_code == 409

        # 4. DELETE unapproved exploring source -> 204 empty body + files removed on disk.
        del_ok = await client.delete(
            f"/api/sources/{src_a}",
            headers=_JSON_WRITE_HEADERS,
        )
        assert del_ok.status_code == 204
        assert del_ok.content == b""
        assert not snap_dir.exists()
        assert (await client.get(f"/api/sources/{src_a}")).status_code == 404

        # Deleting missing source -> 404.
        del_missing = await client.delete(
            f"/api/sources/{src_a}",
            headers=_JSON_WRITE_HEADERS,
        )
        assert del_missing.status_code == 404

        # 5. Explore + approve source B -> DELETE approved returns 409 -> re-explore (keep & reset).
        resp_b = await client.post(
            "/api/sources/explore",
            headers=_JSON_WRITE_HEADERS,
            json={"name": "Source B", "seed_url": "https://example.org/b"},
        )
        assert resp_b.status_code == 202
        start_b = ExploreStartResponse.model_validate(resp_b.json())
        src_b = start_b.source.source_id
        sess_b1 = start_b.session.session_id
        await app.state.explore_service.wait_for_session(sess_b1, timeout_s=5.0)

        app_b1 = await client.post(
            f"/api/explore-sessions/{sess_b1}/approve",
            headers=_JSON_WRITE_HEADERS,
            content=b"{}",
        )
        assert app_b1.status_code == 200

        # DELETE approved source -> 409 Conflict.
        del_approved = await client.delete(
            f"/api/sources/{src_b}",
            headers=_JSON_WRITE_HEADERS,
        )
        assert del_approved.status_code == 409
        # confirm=false is the same as omitting it.
        del_unconfirmed = await client.delete(
            f"/api/sources/{src_b}?confirm=false",
            headers=_JSON_WRITE_HEADERS,
        )
        assert del_unconfirmed.status_code == 409

        # Seed a record & change_event on source B to verify re-explore keep vs reset semantics.
        now = datetime.now(UTC)

        def _seed_history(conn: sqlite3.Connection) -> None:
            RecordRepository.upsert_many(
                conn,
                src_b,
                [
                    Record(
                        record_key="ITEM-1",
                        data={"id": "ITEM-1", "title": "Old", "amount": 1500},
                        status="active",
                        first_seen=now,
                        last_seen=now,
                    )
                ],
            )
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_hist_1",
                    source_id=src_b,
                    spec_version=1,
                    status="ok",
                    started_at=now,
                    finished_at=now,
                    duration_ms=10.0,
                ),
            )
            ChangeEventRepository.insert_many(
                conn,
                [
                    ChangeEvent(
                        event_id="evt_hist_1",
                        source_id=src_b,
                        run_id="run_hist_1",
                        record_key="ITEM-1",
                        kind="new",
                        after={"id": "ITEM-1"},
                        created_at=now,
                    )
                ],
            )

        await app.state.db.run(_seed_history)

        # Re-explore keeping Schema Lock (confirm_schema_reset=False) -> 202
        re1_resp = await client.post(
            f"/api/sources/{src_b}/re-explore",
            headers=_JSON_WRITE_HEADERS,
            json={"feedback_note": "Fix parser selector", "confirm_schema_reset": False},
        )
        assert re1_resp.status_code == 202
        re1 = ExploreSessionDTO.model_validate(re1_resp.json())
        assert re1.confirm_schema_reset is False
        assert re1.feedback_note == "Fix parser selector"
        await app.state.explore_service.wait_for_session(re1.session_id, timeout_s=5.0)

        app_b2 = await client.post(
            f"/api/explore-sessions/{re1.session_id}/approve",
            headers=_JSON_WRITE_HEADERS,
            content=b"{}",
        )
        assert app_b2.status_code == 200
        approved_b2 = ExploreApproveResponse.model_validate(app_b2.json())
        assert approved_b2.source.active_spec_version == 2
        assert approved_b2.source.active_record_count == 1  # Preserved!

        # Re-explore with confirm_schema_reset=True -> clears records while keeping change_events.
        sandbox._records_fn = lambda _req: [
            {"id": "ITEM-1", "title": "Robotics Fellowship Alpha", "amount": "1500"},
            {"id": "ITEM-2", "title": "Climate Science Grant Beta", "amount": "2000"},
            {"id": "ITEM-3", "title": "Quantum Systems Award Gamma", "amount": "2500"},
        ]
        re2_resp = await client.post(
            f"/api/sources/{src_b}/re-explore",
            headers=_JSON_WRITE_HEADERS,
            json={"feedback_note": "Allow string amount", "confirm_schema_reset": True},
        )
        assert re2_resp.status_code == 202
        re2 = ExploreSessionDTO.model_validate(re2_resp.json())
        assert re2.confirm_schema_reset is True
        await app.state.explore_service.wait_for_session(re2.session_id, timeout_s=5.0)

        app_b3 = await client.post(
            f"/api/explore-sessions/{re2.session_id}/approve",
            headers=_JSON_WRITE_HEADERS,
            content=b"{}",
        )
        assert app_b3.status_code == 200
        approved_b3 = ExploreApproveResponse.model_validate(app_b3.json())
        assert approved_b3.source.active_spec_version == 3
        assert approved_b3.source.active_record_count == 0
        assert approved_b3.source.baseline_established is False
        evt_count = await app.state.db.run(
            lambda conn: ChangeEventRepository.count_by_source(conn, src_b)
        )
        assert evt_count == 1  # Change event history preserved!

        # 404s on unknown IDs and 503 when LLM is unconfigured on /re-explore & /reject(retry=True).
        assert (
            await client.post(
                "/api/sources/src_unknown/re-explore",
                headers=_JSON_WRITE_HEADERS,
                json={},
            )
        ).status_code == 404
        assert (
            await client.post(
                "/api/explore-sessions/exp_unknown/approve",
                headers=_JSON_WRITE_HEADERS,
                content=b"{}",
            )
        ).status_code == 404
        assert (
            await client.post(
                "/api/explore-sessions/exp_unknown/reject",
                headers=_JSON_WRITE_HEADERS,
                json={},
            )
        ).status_code == 404

        # Unconfigured LLM -> 503 on /re-explore and /reject(retry=True); retry=False still works.
        await app.state.db.run(
            lambda conn: ExploreSessionRepository.insert(
                conn,
                ExploreSessionRow(
                    session_id="exp_no_llm_awaiting",
                    source_id=src_b,
                    state="awaiting_approval",
                    seed_url="https://example.org/b",
                    created_at=datetime.now(UTC),
                    updated_at=datetime.now(UTC),
                    finished_at=datetime.now(UTC),
                ),
            )
        )
        _wire_stub_services(app, fetcher=fetcher, sandbox_runner=sandbox, llm=None)
        assert (
            await client.post(
                f"/api/sources/{src_b}/re-explore",
                headers=_JSON_WRITE_HEADERS,
                json={},
            )
        ).status_code == 503
        assert (
            await client.post(
                "/api/explore-sessions/exp_no_llm_awaiting/reject",
                headers=_JSON_WRITE_HEADERS,
                json={"retry": True},
            )
        ).status_code == 503
        no_llm_reject_ok = await client.post(
            "/api/explore-sessions/exp_no_llm_awaiting/reject",
            headers=_JSON_WRITE_HEADERS,
            json={"retry": False},
        )
        assert no_llm_reject_ok.status_code == 200

        # An approved source with history is deleted only with confirm=true, and all of its
        # records, runs and specs go with it.
        assert (await client.get(f"/api/sources/{src_b}")).json()["active_spec_version"] is not None
        del_confirmed = await client.delete(
            f"/api/sources/{src_b}?confirm=true",
            headers=_JSON_WRITE_HEADERS,
        )
        assert del_confirmed.status_code == 204
        assert (await client.get(f"/api/sources/{src_b}")).status_code == 404

        def _count_rows(conn: sqlite3.Connection) -> int:
            total = 0
            for table in ("records", "runs", "source_specs", "change_events"):
                row = conn.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE source_id = ?", (src_b,)
                ).fetchone()
                total += int(row[0])
            return total

        assert await app.state.db.run(_count_rows) == 0


async def test_sources_list_detail_and_health_expose_m2c_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /api/sources, /api/sources/{id}, /probation, and /api/health expose all M2c fields."""
    db_file = tmp_path / "m2c_projections.db"
    app = create_app(db_path=db_file)
    base_time = datetime(2026, 12, 10, 10, 0, 0, tzinfo=UTC)
    t_run = base_time + timedelta(minutes=15)

    async with _lifespan_client(app) as client:
        # 1. /api/health defaults: sandbox_image_pin_source='none', llm_configured=False
        health_default = HealthResponse.model_validate((await client.get("/api/health")).json())
        assert health_default.sandbox_image_pin_source == "none"
        assert health_default.llm_configured is False

        # Seed 3 distinct sources:
        # (a) brand-new exploring draft (active_spec_version=None)
        # (b) built-in scripted source with 60 events at last_run_at (> 50 page cap, m2)
        # (c) code source returned to exploring after Canary failure on v1 (with diff_table)
        builtin_spec = build_fixture_announcements_spec("https://example.org/builtin")
        code_spec_v1 = SourceSpec(
            version=1,
            fetch_plan=FetchPlan(seed_urls=["https://example.org/code"]),
            record_schema=_make_schema(),
            record_key=["id"],
            expectations=Expectations(min_records=2),
            extractor=ExtractorCode(source=_DYNAMIC_EXTRACTOR_CODE),
            summary="Code extractor v1",
        )
        code_spec_v2 = code_spec_v1.model_copy(
            update={"version": 2, "summary": "Code extractor v2"}
        )

        def _seed(conn: sqlite3.Connection) -> None:
            # (a) Brand-new exploring source
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_draft",
                    name="New Draft Source",
                    seed_url="https://example.org/draft",
                    active_spec_version=None,
                    graduation_state="exploring",
                    health_state="healthy",
                    schema_locked=False,
                    probation_verified_runs=0,
                    probation_required_runs=2,
                    created_at=base_time,
                    updated_at=base_time,
                ),
            )
            ExploreSessionRepository.insert(
                conn,
                ExploreSessionRow(
                    session_id="exp_draft_1",
                    source_id="src_draft",
                    state="failed",
                    seed_url="https://example.org/draft",
                    failure_reason="Fetch timeout",
                    created_at=base_time,
                    updated_at=base_time + timedelta(seconds=5),
                    finished_at=base_time + timedelta(seconds=5),
                ),
            )

            # (b) Built-in scripted source with 60 non-quarantined events at t_run (m2)
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_builtin",
                    name="Builtin Scholarships",
                    seed_url="https://example.org/builtin",
                    active_spec_version=1,
                    graduation_state="scripted",
                    health_state="healthy",
                    baseline_established=True,
                    schema_locked=True,
                    probation_verified_runs=2,
                    probation_required_runs=2,
                    last_run_at=t_run,
                    last_healthy_at=t_run,
                    created_at=base_time + timedelta(seconds=1),
                    updated_at=t_run,
                ),
            )
            SourceSpecRepository.insert(conn, "src_builtin", builtin_spec, created_at=base_time)
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_builtin_1",
                    source_id="src_builtin",
                    spec_version=1,
                    status="ok",
                    started_at=t_run - timedelta(seconds=2),
                    finished_at=t_run,
                    duration_ms=2000.0,
                    records_extracted=60,
                    changes_detected=60,
                ),
            )
            events: list[ChangeEvent] = []
            for i in range(25):
                events.append(
                    ChangeEvent(
                        event_id=f"evt_n_{i:02d}",
                        source_id="src_builtin",
                        run_id="run_builtin_1",
                        record_key=f"N-{i:02d}",
                        kind="new",
                        after={"id": f"N-{i:02d}"},
                        created_at=t_run,
                    )
                )
            for i in range(20):
                events.append(
                    ChangeEvent(
                        event_id=f"evt_c_{i:02d}",
                        source_id="src_builtin",
                        run_id="run_builtin_1",
                        record_key=f"C-{i:02d}",
                        kind="changed",
                        changed_fields=["title"],
                        before={"title": "A"},
                        after={"title": "B"},
                        created_at=t_run,
                    )
                )
            for i in range(15):
                events.append(
                    ChangeEvent(
                        event_id=f"evt_g_{i:02d}",
                        source_id="src_builtin",
                        run_id="run_builtin_1",
                        record_key=f"G-{i:02d}",
                        kind="gone",
                        before={"id": f"G-{i:02d}"},
                        created_at=t_run,
                    )
                )
            # Quarantined event at t_run MUST NOT be counted in latest_run_summary.
            events.append(
                ChangeEvent(
                    event_id="evt_q_1",
                    source_id="src_builtin",
                    run_id="run_builtin_1",
                    record_key="Q-01",
                    kind="new",
                    quarantined=True,
                    created_at=t_run,
                )
            )
            ChangeEventRepository.insert_many(conn, events)

            # (c) Code source with v1 Canary failure (incl. diff_table) + pruned-snapshot row
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_code_fail",
                    name="Code Canary Failed",
                    seed_url="https://example.org/code",
                    active_spec_version=1,
                    graduation_state="exploring",
                    health_state="healthy",
                    baseline_established=True,
                    schema_locked=True,
                    probation_verified_runs=0,
                    probation_required_runs=2,
                    last_run_at=t_run,
                    created_at=base_time + timedelta(seconds=2),
                    updated_at=t_run,
                ),
            )
            SourceSpecRepository.insert(conn, "src_code_fail", code_spec_v1, created_at=base_time)
            SourceSpecRepository.insert(conn, "src_code_fail", code_spec_v2, created_at=t_run)
            RunRepository.insert(
                conn,
                RunRow(
                    run_id="run_code_q",
                    source_id="src_code_fail",
                    spec_version=1,
                    status="sandbox_unavailable",
                    started_at=t_run - timedelta(seconds=1),
                    finished_at=t_run,
                    duration_ms=100.0,
                    error_message="sandbox_unavailable: Docker daemon down",
                ),
            )
            ProbationVerificationRepository.insert(
                conn,
                ProbationVerificationRow(
                    verification_id="pv_fail_v1",
                    source_id="src_code_fail",
                    spec_version=1,
                    run_id=None,
                    bundle_id=None,  # Simulates pruned snapshot (ON DELETE SET NULL)
                    record_set_fingerprint="fp_v1_fail",
                    outcome="failed",
                    overlap_score=0.25,
                    grounded_canary_count=4,
                    canary_model="fake/canary",
                    used_distinct_model=True,
                    llm_calls=2,
                    total_tokens=600,
                    diff_table=[
                        {
                            "key": "ITEM-1",
                            "field": "amount",
                            "canary_value": 1500,
                            "extractor_value": 1200,
                            "status": "mismatch",
                        }
                    ],
                    detail="canary_mismatch: overlap 0.25 < 0.60",
                    created_at=t_run,
                ),
            )

        await app.state.db.run(_seed)

        # GET /api/sources returns all 3 sources with accurate M2c fields.
        list_resp = await client.get("/api/sources")
        assert list_resp.status_code == 200
        by_id = {
            item.source_id: item
            for item in (SourceSummaryDTO.model_validate(x) for x in list_resp.json())
        }
        assert set(by_id.keys()) == {"src_draft", "src_builtin", "src_code_fail"}

        assert by_id["src_draft"].active_spec_version is None
        assert by_id["src_draft"].extractor_kind is None
        assert by_id["src_draft"].seed_url == "https://example.org/draft"
        assert by_id["src_draft"].latest_explore_state == "failed"

        assert by_id["src_builtin"].active_spec_version == 1
        assert by_id["src_builtin"].extractor_kind == "builtin"
        assert by_id["src_builtin"].probation_verified_runs == 2
        assert by_id["src_builtin"].latest_explore_state is None

        assert by_id["src_code_fail"].active_spec_version == 1
        assert by_id["src_code_fail"].extractor_kind == "code"
        assert by_id["src_code_fail"].last_run_status == "sandbox_unavailable"

        # GET /api/sources/src_draft (nullable active_spec_version!) -> 200 OK
        draft_detail = SourceDetailDTO.model_validate(
            (await client.get("/api/sources/src_draft")).json()
        )
        assert draft_detail.active_spec_version is None
        assert draft_detail.extractor_kind is None
        assert draft_detail.record_schema is None
        assert draft_detail.record_key == []
        assert draft_detail.schema_locked is False
        assert draft_detail.latest_run_summary is None
        assert draft_detail.latest_probation_failure is None

        # GET /api/sources/src_builtin -> latest_run_summary counts all 60 events!
        builtin_detail = SourceDetailDTO.model_validate(
            (await client.get("/api/sources/src_builtin")).json()
        )
        assert builtin_detail.extractor_kind == "builtin"
        assert builtin_detail.schema_locked is True
        assert builtin_detail.latest_run_summary == LatestRunSummaryDTO(
            new_count=25,
            changed_count=20,
            gone_count=15,
            total_events=60,
        )
        assert builtin_detail.latest_probation_failure is None

        # GET /api/sources/src_code_fail -> latest_probation_failure populated for active v1!
        code_detail_v1 = SourceDetailDTO.model_validate(
            (await client.get("/api/sources/src_code_fail")).json()
        )
        assert code_detail_v1.extractor_kind == "code"
        assert code_detail_v1.schema_locked is True
        assert code_detail_v1.last_run_status == "sandbox_unavailable"
        assert code_detail_v1.latest_probation_failure is not None
        assert code_detail_v1.latest_probation_failure.verification_id == "pv_fail_v1"
        assert code_detail_v1.latest_probation_failure.bundle_id is None
        assert code_detail_v1.latest_probation_failure.diff_table == [
            CanaryDiffRowDTO(
                key="ITEM-1",
                field="amount",
                canary_value=1500,
                extractor_value=1200,
                status="mismatch",
            )
        ]

        # When active_spec_version advances to v2, latest_probation_failure is scoped to v2 -> None!
        def _bump_to_v2(conn: sqlite3.Connection) -> None:
            row = SourceRepository.get(conn, "src_code_fail")
            assert row is not None
            SourceRepository.update(
                conn,
                row.model_copy(
                    update={"active_spec_version": 2, "updated_at": t_run + timedelta(seconds=10)}
                ),
            )

        await app.state.db.run(_bump_to_v2)
        code_detail_v2 = SourceDetailDTO.model_validate(
            (await client.get("/api/sources/src_code_fail")).json()
        )
        assert code_detail_v2.active_spec_version == 2
        assert code_detail_v2.latest_probation_failure is None

        prob_v2 = ProbationStatusResponse.model_validate(
            (await client.get("/api/sources/src_code_fail/probation")).json()
        )
        assert prob_v2.active_spec_version == 2
        assert prob_v2.latest_failure is None
        assert len(prob_v2.verifications) == 1
        assert prob_v2.verifications[0].bundle_id is None

    # 2. Verify /api/health reports sandbox_image_pin_source ('file' and 'env') + llm_configured.
    valid_digest = "sha256:" + ("a" * 64)
    file_dir = tmp_path / "pin_file_app"
    file_dir.mkdir()
    write_persisted_sandbox_image_id(file_dir / SANDBOX_IMAGE_ID_FILENAME, valid_digest)
    monkeypatch.delenv(FAREN_SANDBOX_IMAGE_DIGEST_ENV, raising=False)
    app_file = create_app(
        db_path=file_dir / "faren.db",
        llm=_make_router(explorer_responses=[]),
    )
    async with _lifespan_client(app_file) as client_file:
        health_file = HealthResponse.model_validate((await client_file.get("/api/health")).json())
        assert health_file.sandbox_image_pin_source == "file"
        assert health_file.llm_configured is True

    monkeypatch.setenv(FAREN_SANDBOX_IMAGE_DIGEST_ENV, valid_digest)
    app_env = create_app(
        db_path=tmp_path / "pin_env_app" / "faren.db",
        llm=ForbiddenLLM(),
    )
    async with _lifespan_client(app_env) as client_env:
        health_env = HealthResponse.model_validate((await client_env.get("/api/health")).json())
        assert health_env.sandbox_image_pin_source == "env"
        assert health_env.llm_configured is False


async def test_corrupt_diff_table_entries_skipped_with_warning_and_no_500(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Important #1: malformed/legacy diff_table rows are logged & skipped instead of 500."""
    app = create_app(db_path=tmp_path / "corrupt_diff.db", llm=ForbiddenLLM())
    now = datetime(2026, 12, 10, 14, 0, 0, tzinfo=UTC)
    code_spec = SourceSpec(
        version=1,
        fetch_plan=FetchPlan(seed_urls=["https://example.org/corrupt"]),
        record_schema=_make_schema(),
        record_key=["id"],
        expectations=Expectations(min_records=1),
        extractor=ExtractorCode(source=_DYNAMIC_EXTRACTOR_CODE),
        summary="Extractor v1",
    )

    async with _lifespan_client(app) as client:

        def _seed(conn: sqlite3.Connection) -> None:
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_corrupt_diff",
                    name="Corrupt Diff Source",
                    seed_url="https://example.org/corrupt",
                    active_spec_version=1,
                    graduation_state="exploring",
                    schema_locked=True,
                    created_at=now,
                    updated_at=now,
                ),
            )
            SourceSpecRepository.insert(conn, "src_corrupt_diff", code_spec, created_at=now)
            ProbationVerificationRepository.insert(
                conn,
                ProbationVerificationRow(
                    verification_id="pv_corrupt_1",
                    source_id="src_corrupt_diff",
                    spec_version=1,
                    run_id=None,
                    bundle_id=None,
                    record_set_fingerprint="fp_corrupt",
                    outcome="failed",
                    overlap_score=0.2,
                    grounded_canary_count=4,
                    llm_calls=1,
                    total_tokens=200,
                    diff_table=[
                        {
                            "record_key": "LEGACY-1",
                            "field": "amount",
                            "status": "mismatch",
                        },
                        {
                            "key": "ITEM-1",
                            "field": "amount",
                            "canary_value": 1500,
                            "extractor_value": 1200,
                            "status": "mismatch",
                        },
                        {
                            "key": "BAD-STATUS",
                            "field": "title",
                            "status": "corrupt_enum",
                        },
                    ],
                    detail="canary_mismatch: corrupt rows test",
                    created_at=now,
                ),
            )

        await app.state.db.run(_seed)

        with caplog.at_level(logging.WARNING, logger="faren.api.sources_router"):
            detail_resp = await client.get("/api/sources/src_corrupt_diff")
            prob_resp = await client.get("/api/sources/src_corrupt_diff/probation")

        assert detail_resp.status_code == 200
        assert prob_resp.status_code == 200

        expected_row = CanaryDiffRowDTO(
            key="ITEM-1",
            field="amount",
            canary_value=1500,
            extractor_value=1200,
            status="mismatch",
        )
        detail = SourceDetailDTO.model_validate(detail_resp.json())
        assert detail.latest_probation_failure is not None
        assert detail.latest_probation_failure.verification_id == "pv_corrupt_1"
        assert detail.latest_probation_failure.diff_table == [expected_row]

        prob = ProbationStatusResponse.model_validate(prob_resp.json())
        assert prob.latest_failure is not None
        assert prob.latest_failure.diff_table == [expected_row]
        assert len(prob.verifications) == 1
        assert prob.verifications[0].diff_table == [expected_row]

        warn_messages = [
            rec.getMessage() for rec in caplog.records if rec.levelno == logging.WARNING
        ]
        assert any("pv_corrupt_1" in msg for msg in warn_messages)


async def test_approve_reloads_source_in_single_snapshot_and_returns_500_if_reload_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Important #2: /approve re-fetches SourceRow in one snapshot and returns 500 if missing."""
    import faren.api.explore_router as explore_router_mod

    app = create_app(db_path=tmp_path / "approve_reload.db")
    async with _lifespan_client(app) as client:
        fetcher = _StubFetcher(html=_V1_HTML)
        sandbox = _StubCodeSandboxRunner()
        router = _make_router(
            explorer_responses=[
                RawLLMOutcome(
                    text=_make_propose_json(),
                    prompt_tokens=100,
                    completion_tokens=50,
                    total_tokens=150,
                ),
                RawLLMOutcome(
                    text=_make_finish_json(),
                    prompt_tokens=50,
                    completion_tokens=20,
                    total_tokens=70,
                ),
                RawLLMOutcome(
                    text=_make_propose_json(),
                    prompt_tokens=100,
                    completion_tokens=50,
                    total_tokens=150,
                ),
                RawLLMOutcome(
                    text=_make_finish_json(),
                    prompt_tokens=50,
                    completion_tokens=20,
                    total_tokens=70,
                ),
            ],
        )
        _wire_stub_services(app, fetcher=fetcher, sandbox_runner=sandbox, llm=router)

        # 1) Normal approve must call SourceRepository.get inside the post-commit reload snapshot.
        start1 = ExploreStartResponse.model_validate(
            (
                await client.post(
                    "/api/sources/explore",
                    headers=_JSON_WRITE_HEADERS,
                    json={"name": "Snapshot Consistency", "seed_url": "https://example.org/s1"},
                )
            ).json()
        )
        await app.state.explore_service.wait_for_session(start1.session.session_id, timeout_s=5.0)

        seen_reload_ids: list[str] = []
        orig_get = SourceRepository.get

        def _spy_get(conn: sqlite3.Connection, sid: str) -> SourceRow | None:
            seen_reload_ids.append(sid)
            return orig_get(conn, sid)

        monkeypatch.setattr(SourceRepository, "get", staticmethod(_spy_get))
        ok_resp = await client.post(
            f"/api/explore-sessions/{start1.session.session_id}/approve",
            headers=_JSON_WRITE_HEADERS,
            content=b"{}",
        )
        assert ok_resp.status_code == 200
        # Called both inside approve_session tx and inside _load_detail snapshot (>= 2 times).
        assert seen_reload_ids.count(start1.source.source_id) >= 2
        monkeypatch.setattr(SourceRepository, "get", staticmethod(orig_get))

        # 2) If post-commit reload unexpectedly returns None, return 500 (never misleading 404).
        start2 = ExploreStartResponse.model_validate(
            (
                await client.post(
                    "/api/sources/explore",
                    headers=_JSON_WRITE_HEADERS,
                    json={"name": "Post Commit Missing", "seed_url": "https://example.org/s2"},
                )
            ).json()
        )
        await app.state.explore_service.wait_for_session(start2.session.session_id, timeout_s=5.0)

        monkeypatch.setattr(explore_router_mod, "build_source_detail_dto", lambda _c, _s: None)
        fail_resp = await client.post(
            f"/api/explore-sessions/{start2.session.session_id}/approve",
            headers=_JSON_WRITE_HEADERS,
            content=b"{}",
        )
        assert fail_resp.status_code == 500
