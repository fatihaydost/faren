"""L1/L2 tests for M4b Task 7b: Probation Canary & Health Canary PDF preview + XHR grounding."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from faren.agent.canary import CanaryExtractionResponse, CanaryVerifier
from faren.agent.health_canary import HealthCanary, HealthCanaryVerdict
from faren.llm.models import RoleName, RouterResult
from faren.records.models import Expectations, FieldDef, RecordSchema
from faren.sandbox.base import SandboxRequest, SandboxRunResult, SnapshotReader
from faren.sources.models import CapturedXHR, SnapshotBundle, SnapshotDoc
from faren.storage.db import Database
from faren.testing.forbidden_llm import ForbiddenLLM

T0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)

_SCHEMA = RecordSchema(
    fields=[
        FieldDef(name="id", type="str", required=True),
        FieldDef(name="title", type="str", required=True),
    ]
)


class _StubSandboxRunner:
    def __init__(self, result: SandboxRunResult) -> None:
        self.requests: list[SandboxRequest] = []
        self._result = result

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        self.requests.append(request)
        return self._result


class _SingleResponseLLM:
    def __init__(self, payload: Any) -> None:
        self._payload = payload
        self.calls: list[list[dict[str, str]]] = []

    async def complete_structured(
        self,
        *,
        role: RoleName,
        messages: list[dict[str, str]],
        response_model: type[Any],
        budget_key: str,
        **kwargs: Any,
    ) -> RouterResult[Any]:
        del kwargs
        self.calls.append([dict(m) for m in messages])
        parsed = response_model.model_validate(self._payload)
        return RouterResult(
            role=role,
            budget_key=budget_key,
            provider="fake",
            parsed=parsed,
            target_name="fake-canary",
            model="fake/canary:free",
            prompt_tokens=80,
            completion_tokens=40,
            total_tokens=120,
            attempts=[],
            total_latency_ms=8.0,
        )


def _pdf_bundle_and_reader(bundle_id: str = "bnd_pdf_c1") -> tuple[SnapshotBundle, SnapshotReader]:
    raw = b"%PDF-1.4\n1 0 obj <<>> endobj\n%%EOF\n"
    doc = SnapshotDoc(
        url="https://grants.example.org/call.pdf",
        content_type="application/pdf",
        status_code=200,
        sha256=hashlib.sha256(raw).hexdigest(),
        raw_bytes_path="doc_000.bin",
    )
    bundle = SnapshotBundle(
        bundle_id=bundle_id,
        source_id="src_pdf",
        fetched_at=T0,
        documents=[doc],
    )
    return bundle, SnapshotReader.from_mapping(bundle, {"doc_000.bin": raw})


async def test_probation_canary_grounds_pdf_via_sandbox_and_returns_inconclusive_when_docker_down(
    tmp_path: Path,
) -> None:
    del tmp_path
    bundle, reader = _pdf_bundle_and_reader()
    extractor_records = [
        ("G1", {"id": "G1", "title": "Clean Tech Grant 2026"}),
        ("G2", {"id": "G2", "title": "Solar Storage Award"}),
        ("G3", {"id": "G3", "title": "Grid Resilience Call"}),
    ]

    # 1. Working sandbox -> grounds records against sandboxed PDF preview and verifies.
    sandbox_ok = _StubSandboxRunner(
        SandboxRunResult(
            status="ok",
            records=[
                {
                    "page_count": 1,
                    "preview_text": (
                        "--- Page 1/1 ---\n"
                        "G1 | Clean Tech Grant 2026\n"
                        "G2 | Solar Storage Award\n"
                        "G3 | Grid Resilience Call"
                    ),
                    "plain_text": (
                        "G1 Clean Tech Grant 2026 G2 Solar Storage Award G3 Grid Resilience Call"
                    ),
                    "urls": [],
                }
            ],
            logs=[],
            exit_code=0,
            duration_s=0.02,
        )
    )
    llm_ok = _SingleResponseLLM(
        CanaryExtractionResponse(
            records=[
                {"id": "G1", "title": "Clean Tech Grant 2026"},
                {"id": "G2", "title": "Solar Storage Award"},
                {"id": "G3", "title": "Grid Resilience Call"},
            ]
        )
    )
    verifier = CanaryVerifier(llm_ok, sandbox_runner=sandbox_ok)
    res_ok = await verifier.verify(
        source_id="src_pdf",
        bundle=bundle,
        reader=reader,
        schema=_SCHEMA,
        record_key=["id"],
        extractor_records=extractor_records,
        budget_key="source:src_pdf",
    )
    assert res_ok.outcome == "verified"
    assert res_ok.grounded_canary_count == 3
    assert len(sandbox_ok.requests) == 1

    # 2. Docker stopped -> sandbox_unavailable -> inconclusive with ZERO LLM calls (C7).
    sandbox_down = _StubSandboxRunner(
        SandboxRunResult(
            status="sandbox_unavailable",
            records=[],
            logs=[],
            exit_code=-1,
            duration_s=0.01,
            stderr_tail="Cannot connect to Docker daemon",
        )
    )
    verifier_down = CanaryVerifier(ForbiddenLLM(), sandbox_runner=sandbox_down)
    res_down = await verifier_down.verify(
        source_id="src_pdf",
        bundle=bundle,
        reader=reader,
        schema=_SCHEMA,
        record_key=["id"],
        extractor_records=extractor_records,
        budget_key="source:src_pdf",
    )
    assert res_down.outcome == "inconclusive"
    assert res_down.llm_calls == 0
    assert "sandbox" in res_down.detail.lower()


async def test_health_canary_grounds_pdf_via_sandbox_and_returns_inconclusive_when_docker_down(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "hc.db")
    await db.initialize()
    try:
        _, reader = _pdf_bundle_and_reader(bundle_id="bnd_pdf_hc")

        # 1. Working sandbox -> grounds confirmed_drift evidence in sandboxed PDF preview.
        sandbox_ok = _StubSandboxRunner(
            SandboxRunResult(
                status="ok",
                records=[
                    {
                        "page_count": 1,
                        "preview_text": (
                            "--- Page 1/1 ---\n"
                            "Clean Tech Grant 2026\n"
                            "Solar Storage Award\n"
                            "Grid Resilience Call"
                        ),
                        "plain_text": (
                            "Clean Tech Grant 2026 Solar Storage Award Grid Resilience Call"
                        ),
                        "urls": [],
                    }
                ],
                logs=[],
                exit_code=0,
                duration_s=0.02,
            )
        )
        llm_ok = _SingleResponseLLM(
            HealthCanaryVerdict(
                items_present=True,
                estimated_item_count=3,
                sample_evidence=[
                    "Clean Tech Grant 2026",
                    "Solar Storage Award",
                    "Grid Resilience Call",
                ],
                reason="PDF still contains 3 grant calls",
            )
        )
        hc_ok = HealthCanary(llm_ok, db, sandbox_runner=sandbox_ok, now=lambda: T0)
        res_ok = await hc_ok.evaluate(
            source_id="src_pdf",
            spec_version=1,
            reader=reader,
            schema=_SCHEMA,
            expectations=Expectations(min_records=1),
            extracted_count=0,
        )
        assert res_ok.outcome == "confirmed_drift"
        assert res_ok.grounded_evidence_count == 3
        assert len(sandbox_ok.requests) == 1

        # 2. Docker stopped -> inconclusive with ZERO LLM calls and persist_check=False (C7).
        sandbox_down = _StubSandboxRunner(
            SandboxRunResult(
                status="sandbox_unavailable",
                records=[],
                logs=[],
                exit_code=-1,
                duration_s=0.01,
                stderr_tail="Docker stopped",
            )
        )
        hc_down = HealthCanary(ForbiddenLLM(), db, sandbox_runner=sandbox_down, now=lambda: T0)
        res_down = await hc_down.evaluate(
            source_id="src_pdf",
            spec_version=1,
            reader=reader,
            schema=_SCHEMA,
            expectations=Expectations(min_records=1),
            extracted_count=0,
        )
        assert res_down.outcome == "inconclusive"
        assert res_down.llm_calls == 0
        assert res_down.persist_check is False
        assert "sandbox" in res_down.detail.lower()
    finally:
        await db.close()


async def test_canaries_ground_records_extracted_from_browser_captured_xhr(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "xhr_hc.db")
    await db.initialize()
    try:
        # Empty SPA HTML shell where all actual items live inside captured_xhr JSON.
        html_bytes = b"<html><body><div id='root'></div></body></html>"
        xhr_body = (
            b'{"items":['
            b'{"id":"X1","title":"Maritime Fund Call"},'
            b'{"id":"X2","title":"Urban Mobility Grant"},'
            b'{"id":"X3","title":"AgriTech Pilot"}'
            b"]}"
        )
        xhr = CapturedXHR(
            url="https://spa.example.org/api/items",
            method="GET",
            status_code=200,
            content_type="application/json",
            body_sha256=hashlib.sha256(xhr_body).hexdigest(),
            raw_bytes_path="doc_000_xhr_000.bin",
        )
        doc = SnapshotDoc(
            url="https://spa.example.org/list",
            content_type="text/html",
            status_code=200,
            sha256=hashlib.sha256(html_bytes).hexdigest(),
            raw_bytes_path="doc_000.bin",
            captured_xhr=[xhr],
        )
        bundle = SnapshotBundle(
            bundle_id="bnd_spa_xhr",
            source_id="src_spa",
            fetched_at=T0,
            documents=[doc],
        )
        reader = SnapshotReader.from_mapping(
            bundle,
            {"doc_000.bin": html_bytes, "doc_000_xhr_000.bin": xhr_body},
        )

        # Probation Canary grounds records against captured_xhr JSON!
        llm_prob = _SingleResponseLLM(
            CanaryExtractionResponse(
                records=[
                    {"id": "X1", "title": "Maritime Fund Call"},
                    {"id": "X2", "title": "Urban Mobility Grant"},
                    {"id": "X3", "title": "AgriTech Pilot"},
                ]
            )
        )
        verifier = CanaryVerifier(llm_prob)
        prob_res = await verifier.verify(
            source_id="src_spa",
            bundle=bundle,
            reader=reader,
            schema=_SCHEMA,
            record_key=["id"],
            extractor_records=[
                ("X1", {"id": "X1", "title": "Maritime Fund Call"}),
                ("X2", {"id": "X2", "title": "Urban Mobility Grant"}),
                ("X3", {"id": "X3", "title": "AgriTech Pilot"}),
            ],
            budget_key="source:src_spa",
        )
        assert prob_res.outcome == "verified"
        assert prob_res.grounded_canary_count == 3
        assert "Maritime Fund Call" in llm_prob.calls[0][1]["content"]

        # Health Canary also grounds confirmed_drift evidence from captured_xhr JSON!
        llm_hc = _SingleResponseLLM(
            HealthCanaryVerdict(
                items_present=True,
                estimated_item_count=3,
                sample_evidence=[
                    "Maritime Fund Call",
                    "Urban Mobility Grant",
                    "AgriTech Pilot",
                ],
                reason="XHR JSON contains 3 items",
            )
        )
        hc = HealthCanary(llm_hc, db, now=lambda: T0)
        hc_res = await hc.evaluate(
            source_id="src_spa",
            spec_version=1,
            reader=reader,
            schema=_SCHEMA,
            expectations=Expectations(min_records=1),
            extracted_count=0,
        )
        assert hc_res.outcome == "confirmed_drift"
        assert hc_res.grounded_evidence_count == 3
        assert "Maritime Fund Call" in llm_hc.calls[0][1]["content"]
    finally:
        await db.close()
