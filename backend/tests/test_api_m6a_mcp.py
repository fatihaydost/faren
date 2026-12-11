"""API, security, LocalhostGuard, secret 409, and real loopback E2E tests for M6a MCP routes."""

from __future__ import annotations

import ast
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from faren.api.app import create_app
from faren.fetch.ssrf import FetchPolicy
from faren.storage.db import Database
from faren.storage.repositories import (
    McpServerRepository,
    McpServerRow,
    McpToolCallRepository,
    McpToolCallRow,
)
from tests.test_mcp_client_and_registry import (
    _SECRET_VALUE,
    _make_mock_mcp_app,
    _run_loopback_server,
)

_ORIGIN = "http://127.0.0.1:5173"
_WRITE_HEADERS = {
    "Host": "127.0.0.1:8000",
    "Origin": _ORIGIN,
    "Content-Type": "application/json",
}
_READ_HEADERS = {
    "Host": "127.0.0.1:8000",
}


async def _run_app_client(
    app: FastAPI,
) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://127.0.0.1:8000",
    )


async def test_m6a_mcp_routes_localhost_guard_enforced(tmp_path: Path) -> None:
    """M5: Every M6a write route enforces Origin (403) and JSON Content-Type (415)."""
    app = create_app(
        db_path=tmp_path / "guard.db",
        master_key_path=tmp_path / "master.key",
        bind_port=8000,
    )
    async with app.router.lifespan_context(app):
        async with await _run_app_client(app) as client:
            # Missing Origin -> 403
            r_no_origin = await client.post(
                "/api/mcp-servers",
                headers={"Host": "127.0.0.1:8000", "Content-Type": "application/json"},
                json={"name": "NoOrigin", "endpoint_url": "https://mcp.example.com/mcp"},
            )
            assert r_no_origin.status_code == 403

            # Cross-site Sec-Fetch-Site -> 403
            r_cross = await client.post(
                "/api/mcp-servers",
                headers={**_WRITE_HEADERS, "Sec-Fetch-Site": "cross-site"},
                json={"name": "Cross", "endpoint_url": "https://mcp.example.com/mcp"},
            )
            assert r_cross.status_code == 403

            # Wrong Content-Type -> 415
            r_ct = await client.post(
                "/api/mcp-servers",
                headers={
                    "Host": "127.0.0.1:8000",
                    "Origin": _ORIGIN,
                    "Content-Type": "text/plain",
                },
                content="{}",
            )
            assert r_ct.status_code == 415

            # Missing Origin on discover & test & delete -> 403
            for method, path in (
                ("PUT", "/api/mcp-servers/mcp_1"),
                ("DELETE", "/api/mcp-servers/mcp_1"),
                ("POST", "/api/mcp-servers/mcp_1/discover"),
                ("POST", "/api/mcp-servers/mcp_1/tools/search/test"),
            ):
                resp = await client.request(
                    method,
                    path,
                    headers={"Host": "127.0.0.1:8000", "Content-Type": "application/json"},
                    content="{}",
                )
                assert resp.status_code == 403, f"{method} {path} expected 403"


async def test_m6a_mcp_api_full_loopback_lifecycle_and_secret_integrity(tmp_path: Path) -> None:
    """Full API E2E: mcp_token secret, 409 refs, discover, default-deny 403, read_only 200."""
    mock_mcp = _make_mock_mcp_app(
        expected_auth=f"Bearer {_SECRET_VALUE}",
        sse_mode=False,
    )
    with _run_loopback_server(mock_mcp) as (endpoint_url, port):
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", port)}))
        app = create_app(
            db_path=tmp_path / "m6a_api.db",
            master_key_path=tmp_path / "master.key",
            fetch_policy=policy,
            bind_port=8000,
        )
        async with app.router.lifespan_context(app):
            async with await _run_app_client(app) as client:
                # 1. Reject stdio transport, remote plain HTTP, SSRF metadata IP, self-bind-port.
                for bad_payload in (
                    {
                        "name": "Stdio",
                        "transport": "stdio",
                        "endpoint_url": "https://mcp.example.com/mcp",
                    },
                    {"name": "RemoteHttp", "endpoint_url": "http://mcp.example.com/mcp"},
                    {
                        "name": "MetaSSRF",
                        "endpoint_url": "http://169.254.169.254/latest/meta-data",
                    },
                    {"name": "SelfPort", "endpoint_url": "http://127.0.0.1:8000/api/health"},
                ):
                    r_bad = await client.post(
                        "/api/mcp-servers",
                        headers=_WRITE_HEADERS,
                        json=bad_payload,
                    )
                    assert r_bad.status_code == 422, f"Expected 422 for {bad_payload}"

                # 2. Create mcp_token secret via /api/secrets.
                r_sec = await client.post(
                    "/api/secrets",
                    headers=_WRITE_HEADERS,
                    json={
                        "name": "loopback_mcp_token",
                        "kind": "mcp_token",
                        "value": _SECRET_VALUE,
                        "allowed_domains": ["127.0.0.1"],
                    },
                )
                assert r_sec.status_code == 201
                assert r_sec.json()["kind"] == "mcp_token"
                assert r_sec.json()["referenced_by_mcp_server_ids"] == []

                # 3. Create MCP server bound to loopback_mcp_token.
                r_create = await client.post(
                    "/api/mcp-servers",
                    headers=_WRITE_HEADERS,
                    json={
                        "name": "Local Catalog MCP",
                        "endpoint_url": endpoint_url,
                        "auth_secret_name": "loopback_mcp_token",
                        "auth_header_name": "Authorization",
                        "auth_prefix": "Bearer",
                        "enabled": True,
                        "timeout_s": 10.0,
                    },
                )
                assert r_create.status_code == 201
                srv = r_create.json()
                server_id = srv["server_id"]
                assert srv["last_discovered_at"] is None
                assert srv["discovered_tools"] == []

                # Duplicate name -> 409
                r_dup = await client.post(
                    "/api/mcp-servers",
                    headers=_WRITE_HEADERS,
                    json={
                        "name": "Local Catalog MCP",
                        "endpoint_url": endpoint_url,
                    },
                )
                assert r_dup.status_code == 409

                # 4. Verify GET /api/secrets shows referenced_by_mcp_server_ids & blocks DELETE/PUT!
                r_list_sec = await client.get("/api/secrets", headers=_READ_HEADERS)
                assert r_list_sec.status_code == 200
                sec_item = r_list_sec.json()["items"][0]
                assert sec_item["referenced_by_mcp_server_ids"] == [server_id]

                r_del_blocked = await client.request(
                    "DELETE",
                    "/api/secrets/loopback_mcp_token",
                    headers=_WRITE_HEADERS,
                    content="{}",
                )
                assert r_del_blocked.status_code == 409

                r_rot_cookie = await client.put(
                    "/api/secrets/loopback_mcp_token",
                    headers=_WRITE_HEADERS,
                    json={"kind": "cookie"},
                )
                assert r_rot_cookie.status_code == 409

                r_narrow_dom = await client.put(
                    "/api/secrets/loopback_mcp_token",
                    headers=_WRITE_HEADERS,
                    json={"allowed_domains": ["other.example.com"]},
                )
                assert r_narrow_dom.status_code == 409

                # 5. Discover tools over real loopback Streamable HTTP.
                r_disc = await client.post(
                    f"/api/mcp-servers/{server_id}/discover",
                    headers=_WRITE_HEADERS,
                    json={},
                )
                assert r_disc.status_code == 200
                disc_data = r_disc.json()
                assert disc_data["last_discovered_at"] is not None
                assert disc_data["last_error"] is None
                assert disc_data["tool_policies"] == {
                    "search_items": "disabled",
                    "legacy_lookup": "disabled",
                    "create_ticket": "disabled",
                }
                assert _SECRET_VALUE not in json.dumps(disc_data)

                # 6. Default-deny: testing 'disabled' tool returns 403 + logs blocked call.
                r_test_disabled = await client.post(
                    f"/api/mcp-servers/{server_id}/tools/search_items/test",
                    headers=_WRITE_HEADERS,
                    json={"arguments": {"query": "test"}},
                )
                assert r_test_disabled.status_code == 403

                # 7. Set search_items -> read_only and create_ticket -> require_approval.
                r_pol = await client.put(
                    f"/api/mcp-servers/{server_id}",
                    headers=_WRITE_HEADERS,
                    json={
                        "tool_policies": {
                            "search_items": "read_only",
                            "create_ticket": "require_approval",
                        }
                    },
                )
                assert r_pol.status_code == 200
                assert r_pol.json()["tool_policies"]["search_items"] == "read_only"

                # require_approval still returns 403!
                r_test_req = await client.post(
                    f"/api/mcp-servers/{server_id}/tools/create_ticket/test",
                    headers=_WRITE_HEADERS,
                    json={"arguments": {"title": "hello"}},
                )
                assert r_test_req.status_code == 403

                # read_only succeeds with 200 OK and scrubbed output!
                r_test_ok = await client.post(
                    f"/api/mcp-servers/{server_id}/tools/search_items/test",
                    headers=_WRITE_HEADERS,
                    json={"arguments": {"query": "grants"}},
                )
                assert r_test_ok.status_code == 200
                call_data = r_test_ok.json()
                assert call_data["status"] == "ok"
                assert "Found 2 results for grants" in call_data["result_preview"]
                assert _SECRET_VALUE not in json.dumps(call_data)

                # 8. List calls with limit validation.
                r_calls = await client.get(
                    f"/api/mcp-servers/{server_id}/calls?limit=10",
                    headers=_READ_HEADERS,
                )
                assert r_calls.status_code == 200
                assert len(r_calls.json()["items"]) == 3

                r_bad_limit = await client.get(
                    f"/api/mcp-servers/{server_id}/calls?limit=500",
                    headers=_READ_HEADERS,
                )
                assert r_bad_limit.status_code == 422

                # 9. Clearing auth_secret_name clears auth_prefix cleanly (r1) and unlocks DELETE!
                r_clear = await client.put(
                    f"/api/mcp-servers/{server_id}",
                    headers=_WRITE_HEADERS,
                    json={"auth_secret_name": None},
                )
                assert r_clear.status_code == 200
                assert r_clear.json()["auth_secret_name"] is None
                assert r_clear.json()["auth_prefix"] == ""

                r_del_sec_ok = await client.request(
                    "DELETE",
                    "/api/secrets/loopback_mcp_token",
                    headers=_WRITE_HEADERS,
                    content="{}",
                )
                assert r_del_sec_ok.status_code == 200

                # 10. Changing endpoint_url resets tools & policies (C2).
                r_url_change = await client.put(
                    f"/api/mcp-servers/{server_id}",
                    headers=_WRITE_HEADERS,
                    json={"endpoint_url": f"http://127.0.0.1:{port}/mcp?changed=1"},
                )
                assert r_url_change.status_code == 200
                assert r_url_change.json()["discovered_tools"] == []
                assert r_url_change.json()["tool_policies"] == {}
                assert r_url_change.json()["last_discovered_at"] is None

                # 11. Delete MCP server cleanly.
                r_del_srv = await client.request(
                    "DELETE",
                    f"/api/mcp-servers/{server_id}",
                    headers=_WRITE_HEADERS,
                    content="{}",
                )
                assert r_del_srv.status_code == 200
                assert r_del_srv.json() == {"deleted": True, "server_id": server_id}

                r_after = await client.get(f"/api/mcp-servers/{server_id}", headers=_READ_HEADERS)
                assert r_after.status_code == 404


async def test_m6a_startup_prunes_old_mcp_tool_calls_and_clears_state(tmp_path: Path) -> None:
    """M5/m2: Startup prunes mcp_tool_calls > 90d and lifespan finally clears app.state refs."""
    db_path = tmp_path / "prune_mcp.db"
    db = Database(db_path)
    await db.initialize()
    now = datetime.now(UTC)
    old_ts = now - timedelta(days=100)
    recent_ts = now - timedelta(days=2)

    def _seed(conn: sqlite3.Connection) -> None:
        McpServerRepository.create(
            conn,
            McpServerRow(
                server_id="mcp_prune_1",
                name="Prune Test",
                endpoint_url="https://mcp.example.com/mcp",
                created_at=old_ts,
                updated_at=old_ts,
            ),
        )
        McpToolCallRepository.insert(
            conn,
            McpToolCallRow(
                call_id="mc_00000000000000000000000010",
                server_id="mcp_prune_1",
                tool_name="search",
                invocation_kind="test",
                args_json="{}",
                status="ok",
                result_preview="old",
                duration_ms=1,
                created_at=old_ts,
            ),
        )
        McpToolCallRepository.insert(
            conn,
            McpToolCallRow(
                call_id="mc_00000000000000000000000011",
                server_id="mcp_prune_1",
                tool_name="search",
                invocation_kind="test",
                args_json="{}",
                status="ok",
                result_preview="recent",
                duration_ms=1,
                created_at=recent_ts,
            ),
        )

    await db.run(_seed)
    await db.close()

    app = create_app(
        db_path=db_path,
        master_key_path=tmp_path / "master.key",
        mcp_transport=httpx.MockTransport(lambda _req: httpx.Response(500)),
    )
    async with app.router.lifespan_context(app):
        assert app.state.tool_registry is not None
        assert app.state.mcp_client is not None
        async with await _run_app_client(app) as client:
            resp = await client.get(
                "/api/mcp-servers/mcp_prune_1/calls",
                headers=_READ_HEADERS,
            )
            assert resp.status_code == 200
            items: list[dict[str, Any]] = resp.json()["items"]
            assert [item["call_id"] for item in items] == ["mc_00000000000000000000000011"]

    # Lifespan finally MUST clear tool_registry and mcp_client (m2).
    assert app.state.tool_registry is None
    assert app.state.mcp_client is None


def test_m6a_zero_production_asserts_across_faren_package() -> None:
    """M5: Enforce zero AST Assert statements across all production backend/faren/ code."""
    faren_root = Path(__file__).resolve().parents[1] / "faren"
    violations: list[str] = []
    for py_file in sorted(faren_root.rglob("*.py")):
        rel = py_file.relative_to(faren_root).as_posix()
        if rel.startswith("testing/") or rel.startswith("sandbox/image/"):
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assert):
                violations.append(f"{rel}:{node.lineno}")
    assert violations == [], f"Production assert statements found: {violations}"
