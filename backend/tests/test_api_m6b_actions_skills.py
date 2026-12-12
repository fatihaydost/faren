"""End-to-end API, LocalhostGuard, OpenAPI, AST 0-assert, and loopback MCP tests for M6b."""

from __future__ import annotations

import ast
import json
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from faren.agent.analyst import (
    AnalystActionProposal,
    AnalystLLMItem,
    AnalystOutputEnvelopeWithActions,
)
from faren.api.app import create_app
from faren.fetch.ssrf import FetchPolicy
from faren.llm.models import AttemptRecord, RouterResult
from faren.radar.models import ChangeEvent
from faren.records.models import Expectations, FieldDef, Record, RecordSchema
from faren.sources.models import BuiltinExtractorRef, FetchPlan, SourceSpec
from faren.storage.repositories import (
    ChangeEventRepository,
    PendingActionRepository,
    PendingActionRow,
    RadarBriefRepository,
    RadarBriefRow,
    RadarRepository,
    RadarRow,
    RecordRepository,
    RunRepository,
    RunRow,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)

_T0 = datetime(2026, 12, 12, 10, 0, 0, tzinfo=UTC)
_LOCAL_HEADERS: dict[str, str] = {
    "Host": "127.0.0.1:8000",
    "Origin": "http://127.0.0.1:8000",
    "Content-Type": "application/json",
}


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _make_loopback_mcp_app() -> FastAPI:
    app = FastAPI()
    calls: list[dict[str, Any]] = []
    app.state.calls = calls

    @app.post("/mcp")
    async def mcp_endpoint(request: Request) -> Response:
        body = await request.json()
        method = body.get("method")
        req_id = body.get("id")
        if method == "initialize":
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "api-m6b-mcp", "version": "1.0"},
                    },
                }
            )
        if method == "notifications/initialized":
            return Response(status_code=202)
        if method == "tools/list":
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "tools": [
                            {
                                "name": "create_calendar_note",
                                "description": "Create a follow-up calendar note",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {"title": {"type": "string"}},
                                    "required": ["title"],
                                },
                            }
                        ]
                    },
                }
            )
        if method == "tools/call":
            params = body.get("params") or {}
            calls.append(dict(params))
            args = params.get("arguments") or {}
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "isError": False,
                        "content": [{"type": "text", "text": f"Saved note: {args.get('title')}"}],
                    },
                }
            )
        return JSONResponse(
            {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "unknown"}}
        )

    return app


@contextmanager
def _running_loopback_mcp() -> Iterator[tuple[str, int, list[dict[str, Any]]]]:
    port = _find_free_port()
    mcp_app = _make_loopback_mcp_app()
    config = uvicorn.Config(mcp_app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}/mcp", port, mcp_app.state.calls
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


class _ProposingAnalystLLM:
    def __init__(self, server_id: str) -> None:
        self._server_id = server_id

    async def complete_structured(self, **kwargs: Any) -> RouterResult[Any]:
        model_cls = kwargs["response_model"]
        payload = {
            "headline": "New scholarship deadline detected",
            "summary": "A new 2026 scholarship listing appeared.",
            "items": [
                {
                    "source_id": "src_api_m6b",
                    "record_key": "item-1",
                    "priority": "high",
                    "score": 0.92,
                    "reason": "Direct scholarship match.",
                }
            ],
            "action_proposals": [
                {
                    "server_id": self._server_id,
                    "tool_name": "create_calendar_note",
                    "title": "Add scholarship deadline reminder",
                    "rationale": "New deadline requires follow-up before submission closes.",
                    "arguments": {"title": "Scholarship 2026 Deadline"},
                }
            ],
        }
        parsed = model_cls.model_validate(payload)
        bkey = str(kwargs.get("budget_key", "radar:rad_api_m6b"))
        return RouterResult(
            parsed=parsed,
            role="analyst",
            budget_key=bkey,
            provider="fake",
            model="fake/analyst:free",
            target_name="primary",
            prompt_tokens=90,
            completion_tokens=50,
            total_tokens=140,
            attempts=(
                AttemptRecord(
                    role="analyst",
                    budget_key=bkey,
                    target_name="primary",
                    provider="fake",
                    model="fake/analyst:free",
                    attempt_number=1,
                    status="ok",
                    latency_ms=8.0,
                    prompt_tokens=90,
                    completion_tokens=50,
                    total_tokens=140,
                ),
            ),
        )


async def test_m6b_api_localhost_guard_skills_and_hitl_loopback_e2e(tmp_path: Path) -> None:
    with _running_loopback_mcp() as (mcp_url, port, mcp_calls):
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", port)}))
        app = create_app(
            db_path=tmp_path / "m6b_api.db",
            snapshot_dir=tmp_path / "snaps",
            fetch_policy=policy,
            llm=None,
            master_key_path=tmp_path / "master.key",
        )
        async with app.router.lifespan_context(app):
            # I4: ToolRegistry and ActionQueueService share the exact same McpServerLockRegistry!
            assert app.state.tool_registry._locks is app.state.action_queue_service._locks

            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://127.0.0.1:8000"
            ) as c:
                # 1) LocalhostGuard blocks cross-origin (403) and missing JSON Content-Type (415)
                bad_origin = await c.post(
                    "/api/skills",
                    headers={
                        "Host": "127.0.0.1:8000",
                        "Origin": "https://evil.example",
                        "Content-Type": "application/json",
                    },
                    json={"slug": "x", "name": "X", "instructions": "Y"},
                )
                assert bad_origin.status_code == 403
                bad_ct = await c.post(
                    "/api/actions/act_missing/reject",
                    headers={
                        "Host": "127.0.0.1:8000",
                        "Origin": "http://127.0.0.1:8000",
                        "Content-Type": "text/plain",
                    },
                    content="{}",
                )
                assert bad_ct.status_code == 415

                # 2) Create Radar, Skill CRUD, nullable scope_radar_id reset, Export & Import
                rad_resp = await c.post(
                    "/api/radars",
                    headers=_LOCAL_HEADERS,
                    json={"name": "Grants", "description": "Fellowships"},
                )
                assert rad_resp.status_code == 201
                radar_id = rad_resp.json()["radar_id"]

                # Missing scope_radar_id -> 404 (C3)
                bad_rad = await c.post(
                    "/api/skills",
                    headers=_LOCAL_HEADERS,
                    json={
                        "slug": "missing-rad",
                        "name": "Missing Radar",
                        "instructions": "Rule",
                        "scope_radar_id": "rad_does_not_exist",
                    },
                )
                assert bad_rad.status_code == 404

                created_skill = await c.post(
                    "/api/skills",
                    headers=_LOCAL_HEADERS,
                    json={
                        "slug": "grant-filter",
                        "name": 'Grant Filter: "v1" #top',
                        "description": "Prioritize AI grants",
                        "instructions": "Flag AI grants.\n\n---\n\nSkip expired calls.",
                        "tags": ["grants", "ai_2026"],
                        "scope_radar_id": radar_id,
                        "enabled": True,
                    },
                )
                assert created_skill.status_code == 201
                skill_data = created_skill.json()
                skill_id = skill_data["skill_id"]
                assert skill_data["is_builtin"] is False
                assert skill_data["scope_radar_id"] == radar_id

                # PUT without scope_radar_id preserves existing scope
                upd1 = await c.put(
                    f"/api/skills/{skill_id}",
                    headers=_LOCAL_HEADERS,
                    json={"description": "Updated description"},
                )
                assert upd1.status_code == 200
                assert upd1.json()["scope_radar_id"] == radar_id

                # PUT with explicit scope_radar_id: null resets to global (C3)
                upd2 = await c.put(
                    f"/api/skills/{skill_id}",
                    headers=_LOCAL_HEADERS,
                    json={"scope_radar_id": None},
                )
                assert upd2.status_code == 200
                assert upd2.json()["scope_radar_id"] is None

                # PUT with explicit null on non-nullable field returns 422 (W3)
                bad_null = await c.put(
                    f"/api/skills/{skill_id}",
                    headers=_LOCAL_HEADERS,
                    json={"name": None},
                )
                assert bad_null.status_code == 422

                # Export Markdown -> duplicate import returns 409 -> delete -> import 201!
                exp_resp = await c.get(
                    f"/api/skills/{skill_id}/export",
                    headers={"Host": "127.0.0.1:8000"},
                )
                assert exp_resp.status_code == 200
                exported_md = exp_resp.json()["markdown"]
                assert "---" in exported_md

                dup_imp = await c.post(
                    "/api/skills/import",
                    headers=_LOCAL_HEADERS,
                    json={"markdown": exported_md},
                )
                assert dup_imp.status_code == 409

                del_resp = await c.request(
                    "DELETE",
                    f"/api/skills/{skill_id}",
                    headers=_LOCAL_HEADERS,
                    content="{}",
                )
                assert del_resp.status_code == 200
                assert del_resp.json()["deleted"] is True

                re_imp = await c.post(
                    "/api/skills/import",
                    headers=_LOCAL_HEADERS,
                    json={"markdown": exported_md, "scope_radar_id": radar_id},
                )
                assert re_imp.status_code == 201
                assert re_imp.json()["slug"] == "grant-filter"
                assert re_imp.json()["scope_radar_id"] == radar_id

                bad_imp = await c.post(
                    "/api/skills/import",
                    headers=_LOCAL_HEADERS,
                    json={"markdown": "---\nslug: a\nslug: b\nname: Dup\n---\nBody"},
                )
                assert bad_imp.status_code == 422

                # 3) Register loopback MCP server, discover, set require_approval
                srv_resp = await c.post(
                    "/api/mcp-servers",
                    headers=_LOCAL_HEADERS,
                    json={"name": "Calendar MCP", "endpoint_url": mcp_url},
                )
                assert srv_resp.status_code == 201
                server_id = srv_resp.json()["server_id"]

                disc_resp = await c.post(
                    f"/api/mcp-servers/{server_id}/discover",
                    headers=_LOCAL_HEADERS,
                    json={},
                )
                assert disc_resp.status_code == 200
                pol_resp = await c.put(
                    f"/api/mcp-servers/{server_id}",
                    headers=_LOCAL_HEADERS,
                    json={"tool_policies": {"create_calendar_note": "require_approval"}},
                )
                assert pol_resp.status_code == 200

                # 4) Seed change + pending brief, finalize via Analyst -> pending action
                db = app.state.db
                await db.run(
                    lambda conn: _seed_api_brief(conn, radar_id=radar_id, source_id="src_api_m6b")
                )
                app.state.analyst_service._llm = _ProposingAnalystLLM(server_id)
                result = await app.state.analyst_service.finalize_pending_brief("brf_api_m6b")
                assert result is not None
                assert len(result.pending_actions) == 1
                assert mcp_calls == []

                # GET /api/actions returns pending_count=1
                list_resp = await c.get(
                    "/api/actions?status=pending",
                    headers={"Host": "127.0.0.1:8000"},
                )
                assert list_resp.status_code == 200
                list_body = list_resp.json()
                assert list_body["pending_count"] == 1
                assert len(list_body["items"]) == 1
                action_id = list_body["items"][0]["action_id"]

                # Disable tool policy -> POST /approve returns 403 and keeps status=pending
                await c.put(
                    f"/api/mcp-servers/{server_id}",
                    headers=_LOCAL_HEADERS,
                    json={"tool_policies": {"create_calendar_note": "disabled"}},
                )
                forb_resp = await c.post(
                    f"/api/actions/{action_id}/approve",
                    headers=_LOCAL_HEADERS,
                    json={},
                )
                assert forb_resp.status_code == 403
                assert mcp_calls == []

                # Re-enable -> Approve with edited arguments executes real loopback MCP tool!
                await c.put(
                    f"/api/mcp-servers/{server_id}",
                    headers=_LOCAL_HEADERS,
                    json={"tool_policies": {"create_calendar_note": "require_approval"}},
                )
                app_resp = await c.post(
                    f"/api/actions/{action_id}/approve",
                    headers=_LOCAL_HEADERS,
                    json={
                        "arguments": {"title": "Final Approved Reminder"},
                        "decision_note": "Looks accurate",
                    },
                )
                assert app_resp.status_code == 200
                app_body = app_resp.json()
                assert app_body["status"] == "executed"
                assert json.loads(app_body["executed_args_json"])["title"] == (
                    "Final Approved Reminder"
                )
                assert "Final Approved Reminder" in (app_body["result_preview"] or "")
                assert len(mcp_calls) == 1

                # Double-approve -> 409; pending_count is now 0
                dup_app = await c.post(
                    f"/api/actions/{action_id}/approve",
                    headers=_LOCAL_HEADERS,
                    json={},
                )
                assert dup_app.status_code == 409
                after_list = await c.get(
                    "/api/actions?status=executed",
                    headers={"Host": "127.0.0.1:8000"},
                )
                assert after_list.status_code == 200
                assert after_list.json()["pending_count"] == 0
                assert len(after_list.json()["items"]) == 1

                # Reject another pending action -> 200
                await db.run(
                    lambda conn: PendingActionRepository.insert(
                        conn,
                        PendingActionRow(
                            action_id="act_to_reject",
                            radar_id=radar_id,
                            server_id=server_id,
                            server_name_snapshot="Calendar MCP",
                            tool_name="create_calendar_note",
                            title="Optional reminder",
                            status="pending",
                            expires_at=datetime.now(UTC) + timedelta(days=7),
                            created_at=datetime.now(UTC),
                        ),
                    )
                )
                rej_resp = await c.post(
                    "/api/actions/act_to_reject/reject",
                    headers=_LOCAL_HEADERS,
                    json={"decision_note": "Skip"},
                )
                assert rej_resp.status_code == 200
                assert rej_resp.json()["status"] == "rejected"
                assert rej_resp.json()["decision_note"] == "Skip"

        # Lifespan finally cleans up M6b services cleanly (I4)
        assert app.state.action_queue_service is None
        assert app.state.skill_service is None


def _seed_api_brief(conn: Any, *, radar_id: str, source_id: str) -> None:
    SourceRepository.insert(
        conn,
        SourceRow(
            source_id=source_id,
            name="API Grants Source",
            seed_url="https://grants.example.org/api",
            active_spec_version=1,
            graduation_state="scripted",
            health_state="healthy",
            baseline_established=True,
            radar_id=radar_id,
            created_at=_T0,
            updated_at=_T0,
        ),
    )
    schema = RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True, track_changes=False),
            FieldDef(name="title", type="str", required=True, track_changes=True),
        ],
    )
    SourceSpecRepository.insert(
        conn,
        source_id,
        SourceSpec(
            version=1,
            fetch_plan=FetchPlan(seed_urls=["https://grants.example.org/api"]),
            record_schema=schema,
            record_key=["id"],
            expectations=Expectations(min_records=1),
            extractor=BuiltinExtractorRef(kind="builtin", builtin_id="fixture_announcements_v1"),
            author="manual",
            summary="seed",
        ),
        created_at=_T0,
    )
    RecordRepository.upsert_many(
        conn,
        source_id,
        [
            Record(
                record_key="item-1",
                data={"id": "item-1", "title": "Scholarship 2026"},
                first_seen=_T0,
                last_seen=_T0,
                status="active",
            )
        ],
    )
    RunRepository.insert(
        conn,
        RunRow(
            run_id="run_api_m6b",
            source_id=source_id,
            spec_version=1,
            status="ok",
            records_extracted=1,
            started_at=_T0,
            finished_at=_T0,
            duration_ms=5.0,
        ),
    )
    ChangeEventRepository.insert_many(
        conn,
        [
            ChangeEvent(
                event_id="chg_api_1",
                source_id=source_id,
                run_id="run_api_m6b",
                kind="new",
                record_key="item-1",
                after={"id": "item-1", "title": "Scholarship 2026"},
                created_at=_T0,
            )
        ],
    )
    RadarBriefRepository.insert(
        conn,
        RadarBriefRow(
            brief_id="brf_api_m6b",
            radar_id=radar_id,
            source_id=source_id,
            run_id="run_api_m6b",
            headline="",
            summary="",
            items=[],
            source_ids=[source_id],
            change_event_ids=["chg_api_1"],
            status="pending",
            created_at=_T0,
        ),
    )


def test_zero_production_asserts_across_backend_faren() -> None:
    """AST hygiene gate: ZERO production ``assert`` statements under backend/faren/ (H5)."""
    faren_root = Path(__file__).resolve().parents[1] / "faren"
    hits: list[str] = []
    for path in sorted(faren_root.rglob("*.py")):
        if "testing" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assert):
                hits.append(f"{path.relative_to(faren_root)}:{node.lineno}")
    assert hits == [], f"Found production assert statements: {hits}"
    # Keep import used
    assert AnalystActionProposal is not None and AnalystLLMItem is not None
    assert AnalystOutputEnvelopeWithActions is not None
    assert RadarRepository is not None and RadarRow is not None
    assert pytest is not None
