"""Comprehensive unit and real loopback Streamable HTTP tests for M6a MCP client & registry."""

from __future__ import annotations

import asyncio
import json
import socket
import sqlite3
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from cryptography.fernet import Fernet
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from faren.actions.mcp_client import McpClientError, McpClientManager
from faren.actions.models import (
    validate_mcp_auth_prefix,
    validate_mcp_endpoint_url_static,
    validate_mcp_session_id,
    validate_mcp_tool_name,
)
from faren.actions.registry import (
    McpPolicyForbiddenError,
    McpServerBusyError,
    McpServerConflictError,
    McpToolNotFoundError,
    McpValidationError,
    ToolRegistry,
)
from faren.fetch.ssrf import FetchPolicy
from faren.sources.models import FetchPlan, SourceSpec
from faren.storage.db import Database
from faren.storage.repositories import (
    AuditLogRepository,
    McpServerRepository,
    McpServerRow,
    McpToolCallRepository,
    McpToolCallRow,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.storage.secrets import (
    DatabaseSecretResolver,
    SecretInUseError,
    SecretStore,
    is_header_compatible_with_kind,
    validate_secret_header_bindings_for_plan,
)

_T0 = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
_SECRET_VALUE = "sk-mcp-super-secret-token-987654321"
_SESSION_SECRET = "sess-ephemeral-mcp-token-xyz123"


class _StubDNSResolver:
    def __init__(self, records: dict[str, list[str]]) -> None:
        self._records = records

    async def resolve(self, host: str, port: int) -> list[str]:
        return list(self._records.get(host.lower(), []))


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _make_mock_mcp_app(
    *,
    expected_auth: str | None = None,
    sse_mode: bool = False,
    hang_sse_after_reply: bool = False,
    include_removed_tool: bool = True,
    notify_status: int = 202,
    echo_session_in_error: bool = False,
    delay_s: float = 0.0,
) -> FastAPI:
    """Create a spec-compliant local Streamable HTTP MCP test server."""
    app = FastAPI()
    state: dict[str, Any] = {
        "include_removed_tool": include_removed_tool,
        "seen_headers": [],
        "initialized_calls": 0,
    }
    app.state.test_state = state

    @app.post("/mcp")
    async def mcp_endpoint(request: Request) -> Response:
        if delay_s > 0:
            await asyncio.sleep(delay_s)

        auth_val = request.headers.get("authorization")
        state["seen_headers"].append(dict(request.headers))
        if expected_auth is not None and auth_val != expected_auth:
            return JSONResponse({"error": "unauthorized"}, status_code=401)

        body = await request.json()
        method = body.get("method")
        req_id = body.get("id")

        if method == "notifications/initialized":
            state["initialized_calls"] += 1
            return Response(status_code=notify_status)

        if method == "initialize":
            reply: dict[str, Any] = {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "faren-test-mcp", "version": "1.0.0"},
                },
            }
            return JSONResponse(reply, headers={"Mcp-Session-Id": _SESSION_SECRET})

        if method == "tools/list":
            params = body.get("params") or {}
            cursor = params.get("cursor")
            if cursor is None:
                tools: list[dict[str, Any]] = [
                    {
                        "name": "search_items",
                        "description": f"Search items cleanly (leak test: {_SECRET_VALUE})",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"query": {"type": "string"}},
                        },
                        "annotations": {"readOnlyHint": True},
                    }
                ]
                if state["include_removed_tool"]:
                    tools.append(
                        {
                            "name": "legacy_lookup",
                            "description": "Legacy lookup tool",
                            "inputSchema": {"type": "object"},
                            "annotations": {"readOnlyHint": True},
                        }
                    )
                reply = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"tools": tools, "nextCursor": "page2"},
                }
            else:
                reply = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "tools": [
                            {
                                "name": "create_ticket",
                                "description": "Create an external ticket (side effect)",
                                "inputSchema": {
                                    "type": "object",
                                    "properties": {"title": {"type": "string"}},
                                },
                                "annotations": {"readOnlyHint": False},
                            }
                        ]
                    },
                }

            if sse_mode:
                payload_line = json.dumps(reply)

                async def _sse_gen() -> AsyncIterator[bytes]:
                    yield b": keep-alive comment\n\n"
                    yield (
                        b'data: {"jsonrpc":"2.0","method":"notifications/progress","params":{}}\n\n'
                    )
                    yield f"event: message\ndata: {payload_line}\n\n".encode()
                    if hang_sse_after_reply:
                        # Keep stream open for 30s — incremental client MUST return immediately!
                        await asyncio.sleep(30.0)

                return StreamingResponse(_sse_gen(), media_type="text/event-stream")

            return JSONResponse(reply)

        if method == "tools/call":
            params = body.get("params") or {}
            tool_name = params.get("name")
            args = params.get("arguments") or {}
            if tool_name == "search_items" and args.get("trigger_error"):
                reply = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "isError": True,
                        "content": [
                            {
                                "type": "text",
                                "text": (
                                    f"Upstream error token={_SECRET_VALUE} "
                                    f"session={_SESSION_SECRET}"
                                ),
                            }
                        ],
                    },
                }
            elif tool_name == "search_items":
                reply = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "isError": False,
                        "content": [
                            {
                                "type": "text",
                                "text": (
                                    f"Found 2 results for {args.get('query', '')} "
                                    f"secret={_SECRET_VALUE} sess={_SESSION_SECRET}"
                                ),
                            }
                        ],
                    },
                }
            else:
                msg = "Unknown tool"
                if echo_session_in_error:
                    msg = f"Failed for {_SESSION_SECRET} and {_SECRET_VALUE}"
                reply = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": msg},
                }

            if sse_mode:
                payload_line = json.dumps(reply)

                async def _sse_call() -> AsyncIterator[bytes]:
                    yield b": ping\n\n"
                    yield f"data: {payload_line}\n\n".encode()
                    if hang_sse_after_reply:
                        await asyncio.sleep(30.0)

                return StreamingResponse(_sse_call(), media_type="text/event-stream")

            return JSONResponse(reply)

        return JSONResponse({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601}})

    return app


@contextmanager
def _run_loopback_server(app: FastAPI) -> Iterator[tuple[str, int]]:
    port = _find_free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}/mcp", port
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


async def test_secret_kind_partition_and_mcp_referential_integrity(tmp_path: Path) -> None:
    """C1/M2/m3: strict Tier 1 {header,cookie} vs MCP {header,mcp_token} partition & 409 refs."""
    db = Database(tmp_path / "secrets_ref.db")
    await db.initialize()
    store = SecretStore(Fernet.generate_key())
    policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", 9101)}))

    try:
        assert is_header_compatible_with_kind("Authorization", "header") is True
        assert is_header_compatible_with_kind("Cookie", "cookie") is True
        assert is_header_compatible_with_kind("Authorization", "mcp_token") is False
        assert is_header_compatible_with_kind("Cookie", "mcp_token") is False

        def _seed(conn: sqlite3.Connection) -> None:
            store.create(
                conn,
                name="t1_header",
                kind="header",
                value="Bearer tier1-val",
                allowed_domains=["example.com"],
                now=_T0,
            )
            store.create(
                conn,
                name="mcp_tok",
                kind="mcp_token",
                value=_SECRET_VALUE,
                allowed_domains=["mcp.example.com", "127.0.0.1"],
                allowed_loopback_ips=frozenset({"127.0.0.1"}),
                now=_T0,
            )
            store.create(
                conn,
                name="site_cookie",
                kind="cookie",
                value="sid=abc",
                allowed_domains=["mcp.example.com"],
                now=_T0,
            )

            # Tier 1 source referencing t1_header
            SourceRepository.insert(
                conn,
                SourceRow(
                    source_id="src_01",
                    name="Test Source",
                    seed_url="https://example.com/list",
                    active_spec_version=1,
                    graduation_state="scripted",
                    health_state="healthy",
                    created_at=_T0,
                    updated_at=_T0,
                ),
            )
            spec = SourceSpec(
                version=1,
                author="manual",
                summary="init",
                fetch_plan=FetchPlan(
                    seed_urls=["https://example.com/list"],
                    secret_header_refs={"Authorization": "t1_header"},
                ),
                extractor={"kind": "builtin", "builtin_id": "fixture_items"},
                record_schema={
                    "fields": [{"name": "id", "type": "str", "required": True}],
                },
                record_key=["id"],
            )
            SourceSpecRepository.insert(conn, "src_01", spec, created_at=_T0)

            # Tier 1 validation MUST reject mcp_token (never silently coerce to cookie!).
            bad_plan = FetchPlan(
                seed_urls=["https://mcp.example.com/items"],
                secret_header_refs={"Cookie": "mcp_tok"},
            )
            errs = validate_secret_header_bindings_for_plan(conn, bad_plan, policy=policy)
            assert any("mcp_token" in err for err in errs)

            bad_plan_hdr = FetchPlan(
                seed_urls=["https://mcp.example.com/items"],
                secret_header_refs={"Authorization": "mcp_tok"},
            )
            errs_hdr = validate_secret_header_bindings_for_plan(conn, bad_plan_hdr, policy=policy)
            assert any("mcp_token" in err for err in errs_hdr)

            # Rotating active Tier 1 'header' secret into 'mcp_token' MUST fail with 409!
            with pytest.raises(SecretInUseError) as exc_t1:
                store.update(conn, name="t1_header", kind="mcp_token", now=_T0)
            assert exc_t1.value.referencing_source_ids == ("src_01",)

            # Register MCP server referencing mcp_tok.
            McpServerRepository.create(
                conn,
                McpServerRow(
                    server_id="mcp_01",
                    name="Docs MCP",
                    endpoint_url="https://mcp.example.com/mcp",
                    auth_secret_name="mcp_tok",
                    auth_header_name="Authorization",
                    auth_prefix="Bearer",
                    created_at=_T0,
                    updated_at=_T0,
                ),
            )

            meta = store.get_metadata(conn, name="mcp_tok")
            assert meta is not None
            assert meta.referenced_by_mcp_server_ids == ("mcp_01",)

            all_meta = {m.name: m for m in store.list_metadata(conn)}
            assert all_meta["mcp_tok"].referenced_by_mcp_server_ids == ("mcp_01",)
            assert all_meta["t1_header"].referenced_by_source_ids == ("src_01",)

            # Rotating mcp_tok to 'cookie' MUST fail with SecretInUseError.
            with pytest.raises(SecretInUseError) as exc_cookie:
                store.update(conn, name="mcp_tok", kind="cookie", now=_T0)
            assert exc_cookie.value.referencing_mcp_server_ids == ("mcp_01",)

            # Narrowing allowed_domains to exclude mcp.example.com MUST fail.
            with pytest.raises(SecretInUseError) as exc_dom:
                store.update(
                    conn,
                    name="mcp_tok",
                    allowed_domains=["other.example.com"],
                    now=_T0,
                )
            assert exc_dom.value.referencing_mcp_server_ids == ("mcp_01",)

            # Deleting mcp_tok while referenced MUST fail with SecretInUseError.
            with pytest.raises(SecretInUseError) as exc_del:
                store.delete(conn, name="mcp_tok")
            assert exc_del.value.referencing_mcp_server_ids == ("mcp_01",)

            # DB-level ON DELETE RESTRICT enforces the invariant even for raw SQL DELETE.
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM secrets WHERE name = 'mcp_tok'")

        await db.run(_seed)
    finally:
        await db.close()


def test_static_url_and_token_validators() -> None:
    """C3/M1: static SSRF pre-validation blocks remote http, private IPs, userinfo, self-port."""
    policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", 9200)}))

    assert (
        validate_mcp_endpoint_url_static("https://mcp.example.com/v1/mcp", policy=policy)
        == "https://mcp.example.com/v1/mcp"
    )
    assert (
        validate_mcp_endpoint_url_static(
            "http://127.0.0.1:9200/mcp", policy=policy, self_bind_port=8000
        )
        == "http://127.0.0.1:9200/mcp"
    )

    for bad_url in (
        "http://mcp.example.com/mcp",
        "http://169.254.169.254/latest/meta-data",
        "https://user:pass@mcp.example.com/mcp",
        "http://localhost:9200/mcp",
        "http://127.1:9200/mcp",
        "http://127.0.0.1:8000/mcp",
        "http://127.0.0.1:9999/mcp",
        "file:///etc/passwd",
        "https://mcp.example.com:/mcp",
        "https://mcp.example.com\\evil/mcp",
    ):
        with pytest.raises(ValueError):
            validate_mcp_endpoint_url_static(bad_url, policy=policy, self_bind_port=8000)

    assert validate_mcp_tool_name("search_items.v1:read-only") == "search_items.v1:read-only"
    for bad_name in ("", "bad/name", "has space", "ctrl\nname", "a" * 129):
        with pytest.raises(ValueError):
            validate_mcp_tool_name(bad_name)

    assert validate_mcp_auth_prefix("") == ""
    assert validate_mcp_auth_prefix("Bearer") == "Bearer"
    for bad_prefix in ("Bearer ", "Bad\r\nHeader", "a" * 33):
        with pytest.raises(ValueError):
            validate_mcp_auth_prefix(bad_prefix)

    assert validate_mcp_session_id("abc-123_XYZ") == "abc-123_XYZ"
    for bad_sess in ("", "has space", "line\nbreak", "x" * 257):
        with pytest.raises(ValueError):
            validate_mcp_session_id(bad_sess)


async def test_client_blocks_redirects_remote_http_oversize_and_bad_session_id() -> None:
    """M1/C3: fail-closed on 3xx, remote http://, oversize response, schema bomb, bad session."""
    policy = FetchPolicy()
    resolver = _StubDNSResolver({"mcp.example.com": ["93.184.216.34"]})

    # 1. Remote http:// blocked at runtime even if stored row bypassed static validation.
    client_http = McpClientManager(policy=policy, resolver=resolver)
    row_http = McpServerRow(
        server_id="mcp_http",
        name="Plain HTTP",
        endpoint_url="http://mcp.example.com/mcp",
        created_at=_T0,
        updated_at=_T0,
    )
    with pytest.raises(McpClientError) as exc_http:
        await client_http.discover_tools(row_http)
    assert exc_http.value.code == "ssrf_blocked"

    # 2. 3xx redirect blocked fail-closed (never follows redirect).
    redirect_calls = 0

    def _redirect_handler(request: httpx.Request) -> httpx.Response:
        nonlocal redirect_calls
        redirect_calls += 1
        return httpx.Response(302, headers={"Location": "https://evil.example/steal"})

    client_redir = McpClientManager(
        policy=policy,
        resolver=resolver,
        transport=httpx.MockTransport(_redirect_handler),
    )
    row_https = McpServerRow(
        server_id="mcp_https",
        name="Redirecting",
        endpoint_url="https://mcp.example.com/mcp",
        created_at=_T0,
        updated_at=_T0,
    )
    with pytest.raises(McpClientError) as exc_redir:
        await client_redir.discover_tools(row_https)
    assert exc_redir.value.code == "redirect_blocked"
    assert redirect_calls == 1

    # 3. Bad Mcp-Session-Id containing whitespace/control rejected.
    def _bad_session_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json", "Mcp-Session-Id": "bad session id"},
            json={"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-03-26"}},
        )

    client_bad_sess = McpClientManager(
        policy=policy,
        resolver=resolver,
        transport=httpx.MockTransport(_bad_session_handler),
    )
    with pytest.raises(McpClientError) as exc_sess:
        await client_bad_sess.discover_tools(row_https)
    assert exc_sess.value.code == "protocol_error"

    # 4. Oversize JSON response rejected under max_response_bytes.
    def _big_body_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            content=b"{" + b"a" * 2048 + b"}",
        )

    client_small_cap = McpClientManager(
        policy=policy,
        resolver=resolver,
        transport=httpx.MockTransport(_big_body_handler),
        max_response_bytes=512,
    )
    with pytest.raises(McpClientError) as exc_big:
        await client_small_cap.discover_tools(row_https)
    assert exc_big.value.code == "response_too_large"

    # 5. Oversize inputSchema (> 16 KiB) schema bomb rejected cleanly.
    def _schema_bomb_handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        method = payload.get("method")
        if method == "initialize":
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-03-26"}},
            )
        if method == "notifications/initialized":
            return httpx.Response(204)
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {
                    "tools": [
                        {
                            "name": "bomb_tool",
                            "description": "huge schema",
                            "inputSchema": {"type": "object", "pad": "x" * 20_000},
                        }
                    ]
                },
            },
        )

    client_bomb = McpClientManager(
        policy=policy,
        resolver=resolver,
        transport=httpx.MockTransport(_schema_bomb_handler),
    )
    with pytest.raises(McpClientError) as exc_bomb:
        await client_bomb.discover_tools(row_https)
    assert exc_bomb.value.code == "protocol_error"
    assert "inputSchema" in exc_bomb.value.message


async def test_real_loopback_mcp_lifecycle_sse_early_stop_default_deny_and_redaction(
    tmp_path: Path,
) -> None:
    """End-to-end real TCP loopback MCP: JSON + SSE early-stop, auth, default-deny, locks, reset."""
    app = _make_mock_mcp_app(
        expected_auth=f"Bearer {_SECRET_VALUE}",
        sse_mode=True,
        hang_sse_after_reply=True,
        notify_status=204,
    )
    with _run_loopback_server(app) as (endpoint_url, port):
        db = Database(tmp_path / "loopback_mcp.db")
        await db.initialize()
        store = SecretStore(Fernet.generate_key())
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", port)}))
        resolver = DatabaseSecretResolver(db, store)
        active_secrets = [_SECRET_VALUE]

        def _seed_secrets(conn: sqlite3.Connection) -> None:
            store.create(
                conn,
                name="local_mcp_tok",
                kind="mcp_token",
                value=_SECRET_VALUE,
                allowed_domains=["127.0.0.1"],
                allowed_loopback_ips=frozenset({"127.0.0.1"}),
                now=_T0,
            )
            store.create(
                conn,
                name="cookie_sec",
                kind="cookie",
                value="c=1",
                allowed_domains=["127.0.0.1"],
                allowed_loopback_ips=frozenset({"127.0.0.1"}),
                now=_T0,
            )

        await db.run(_seed_secrets)

        client = McpClientManager(
            policy=policy,
            secret_resolver=resolver,
            secrets_provider=lambda: active_secrets,
            self_bind_port=8000,
        )
        registry = ToolRegistry(
            db=db,
            client=client,
            policy=policy,
            self_bind_port=8000,
            secrets_provider=lambda: active_secrets,
        )

        try:
            # Cookie secret rejected for MCP server creation.
            with pytest.raises(McpValidationError):
                await registry.create_server(
                    name="Bad Cookie Server",
                    endpoint_url=endpoint_url,
                    auth_secret_name="cookie_sec",
                )

            # auth_prefix rejected when auth_secret_name is None.
            with pytest.raises(McpValidationError):
                await registry.create_server(
                    name="Bad Prefix Server",
                    endpoint_url=endpoint_url,
                    auth_secret_name=None,
                    auth_prefix="Bearer",
                )

            # Create disabled server first (verify discover works on disabled servers per m4!).
            created = await registry.create_server(
                name="Loopback Docs MCP",
                endpoint_url=endpoint_url,
                auth_secret_name="local_mcp_tok",
                auth_header_name="Authorization",
                auth_prefix="Bearer",
                enabled=False,
                timeout_s=5.0,
            )
            assert created.enabled is False

            # Duplicate name rejected with 409 conflict.
            with pytest.raises(McpServerConflictError):
                await registry.create_server(
                    name="Loopback Docs MCP",
                    endpoint_url=endpoint_url,
                )

            # Discover over real TCP loopback SSE stream that hangs for 30s after reply:
            # MUST finish quickly (< 3s) proving incremental SSE early-stop!
            t0 = time.monotonic()
            discovered = await registry.discover_server_tools(created.server_id)
            elapsed = time.monotonic() - t0
            assert elapsed < 3.0, f"SSE early-stop failed; took {elapsed:.2f}s"
            assert app.state.test_state["initialized_calls"] == 1
            assert [t.name for t in discovered.discovered_tools] == [
                "search_items",
                "legacy_lookup",
                "create_ticket",
            ]
            # Default-deny: ALL tools strictly default to 'disabled' even when readOnlyHint=True!
            assert discovered.tool_policies == {
                "search_items": "disabled",
                "legacy_lookup": "disabled",
                "create_ticket": "disabled",
            }
            # Secret value MUST be redacted from tool description!
            assert _SECRET_VALUE not in discovered.discovered_tools[0].description

            # Unknown tool_policies key rejected (422).
            with pytest.raises(McpValidationError):
                await registry.update_server(
                    created.server_id,
                    tool_policies={"nonexistent_tool": "read_only"},
                )

            # Unknown tool name in test_tool -> 404.
            with pytest.raises(McpToolNotFoundError):
                await registry.test_tool(
                    created.server_id,
                    tool_name="does_not_exist",
                    arguments={},
                )

            # Disabled server -> 403 + blocked call row recorded!
            await registry.update_server(
                created.server_id,
                tool_policies={"search_items": "read_only", "create_ticket": "require_approval"},
            )
            with pytest.raises(McpPolicyForbiddenError):
                await registry.test_tool(
                    created.server_id,
                    tool_name="search_items",
                    arguments={"query": "faren"},
                )

            # Enable server, verify 'disabled' and 'require_approval' tools are STILL blocked (403).
            await registry.update_server(created.server_id, enabled=True)
            with pytest.raises(McpPolicyForbiddenError):
                await registry.test_tool(
                    created.server_id,
                    tool_name="legacy_lookup",
                    arguments={},
                )
            with pytest.raises(McpPolicyForbiddenError):
                await registry.test_tool(
                    created.server_id,
                    tool_name="create_ticket",
                    arguments={"title": "x"},
                )

            # Oversize arguments (> 8 KiB) rejected before network I/O (422).
            with pytest.raises(McpValidationError):
                await registry.test_tool(
                    created.server_id,
                    tool_name="search_items",
                    arguments={"blob": "z" * 9_000},
                )

            # Read-only tool succeeds over real loopback SSE and scrubs BOTH secret & session ID!
            ok_call = await registry.test_tool(
                created.server_id,
                tool_name="search_items",
                arguments={"query": "scholarships"},
            )
            assert ok_call.status == "ok"
            assert ok_call.result_preview is not None
            assert "Found 2 results for scholarships" in ok_call.result_preview
            assert _SECRET_VALUE not in ok_call.result_preview
            assert _SESSION_SECRET not in ok_call.result_preview

            # Remote isError=True -> status='error' with scrubbed preview and error_message.
            err_call = await registry.test_tool(
                created.server_id,
                tool_name="search_items",
                arguments={"trigger_error": True},
            )
            assert err_call.status == "error"
            assert err_call.error_message is not None
            assert _SECRET_VALUE not in err_call.error_message
            assert _SESSION_SECRET not in err_call.error_message

            # Re-discover when server removes 'legacy_lookup': keeps existing policies, prunes old.
            app.state.test_state["include_removed_tool"] = False
            rediscovered = await registry.discover_server_tools(created.server_id)
            assert rediscovered.tool_policies == {
                "search_items": "read_only",
                "create_ticket": "require_approval",
            }

            # Verify recent calls & 90-day prune.
            calls = await registry.list_tool_calls(created.server_id, limit=25)
            assert len(calls) == 5  # 3 blocked + 1 ok + 1 error

            def _insert_old_and_prune(conn: sqlite3.Connection) -> int:
                McpToolCallRepository.insert(
                    conn,
                    McpToolCallRow(
                        call_id="mc_00000000000000000000000001",
                        server_id=created.server_id,
                        tool_name="search_items",
                        invocation_kind="test",
                        args_json="{}",
                        status="ok",
                        result_preview="old",
                        duration_ms=5,
                        created_at=_T0 - timedelta(days=120),
                    ),
                )
                return McpToolCallRepository.prune_older_than(conn, cutoff=_T0 - timedelta(days=90))

            pruned = await db.run(_insert_old_and_prune)
            assert pruned == 1

            # C2: Changing endpoint_url with non-empty tool_policies rejected (422).
            new_url = f"http://127.0.0.1:{port}/mcp?v=2"
            with pytest.raises(McpValidationError):
                await registry.update_server(
                    created.server_id,
                    endpoint_url=new_url,
                    tool_policies={"search_items": "read_only"},
                )

            # C2: Changing endpoint_url atomically clears discovered_tools, policies, timestamps!
            reset_srv = await registry.update_server(
                created.server_id,
                endpoint_url=new_url,
            )
            assert reset_srv.discovered_tools == []
            assert reset_srv.tool_policies == {}
            assert reset_srv.last_discovered_at is None
            assert reset_srv.last_error is None

            # Verify audit_log captured lifecycle events with zero secret leakage.
            audits = await db.run(
                lambda conn: AuditLogRepository.list_recent(
                    conn, resource_type="mcp_server", resource_id=created.server_id, limit=50
                )
            )
            audit_actions = {a.action for a in audits}
            assert {
                "mcp_server.created",
                "mcp_server.discovered",
                "mcp_server.updated",
                "mcp_tool.test_blocked",
                "mcp_tool.tested",
            }.issubset(audit_actions)
            for audit in audits:
                serialized = json.dumps(audit.detail)
                assert _SECRET_VALUE not in serialized
                assert _SESSION_SECRET not in serialized
        finally:
            await db.close()


async def test_per_server_lock_rejects_concurrent_mutation_and_single_timeout_applies(
    tmp_path: Path,
) -> None:
    """C2/C3: per-server lock raises 409 busy; single total timeout covers full handshake+call."""
    slow_app = _make_mock_mcp_app(delay_s=0.6)
    with _run_loopback_server(slow_app) as (endpoint_url, port):
        db = Database(tmp_path / "lock_timeout.db")
        await db.initialize()
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", port)}))
        client = McpClientManager(policy=policy, self_bind_port=8000)
        registry = ToolRegistry(db=db, client=client, policy=policy, self_bind_port=8000)

        try:
            srv = await registry.create_server(
                name="Slow MCP",
                endpoint_url=endpoint_url,
                timeout_s=1.0,  # 3 steps * 0.6s = 1.8s > single 1.0s deadline!
            )

            discover_task = asyncio.create_task(registry.discover_server_tools(srv.server_id))
            await asyncio.sleep(0.05)
            # Concurrent PUT while discover holds the per-server lock MUST immediately raise 409!
            with pytest.raises(McpServerBusyError):
                await registry.update_server(srv.server_id, enabled=False)

            # Single total timeout across initialize -> initialized -> tools/list MUST trigger!
            with pytest.raises(McpClientError) as exc_to:
                await discover_task
            assert exc_to.value.code == "timeout"

            reloaded = await registry.get_server(srv.server_id)
            assert reloaded.last_error is not None
            assert "timed out" in reloaded.last_error
        finally:
            await db.close()


class _ChunkedAsyncStream(httpx.AsyncByteStream):
    """Yields exact byte chunks (optionally hanging after the last chunk to test early-stop)."""

    def __init__(self, chunks: list[bytes], *, hang_after: bool = False) -> None:
        self._chunks = chunks
        self._hang_after = hang_after

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk
        if self._hang_after:
            await asyncio.sleep(30.0)


async def test_sse_split_crlf_early_stop_and_bool_id_rejection() -> None:
    """I1/m1: SSE boundary split across \\r\\n\\r + \\n returns early and rejects bool id=True."""
    policy = FetchPolicy()
    resolver = _StubDNSResolver({"mcp.example.com": ["93.184.216.34"]})

    def _handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        method = payload.get("method")
        if method == "initialize":
            # First event has id=True (MUST NOT match id=1!), second event has id=1 with \r\n\r+\n!
            chunks = [
                b'data: {"jsonrpc":"2.0","id":true,"result":{"protocolVersion":"bad"}}\r\n\r',
                b"\n",
                b'data: {"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-03-26"}}\r\n\r',
                b"\n",
            ]
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                stream=_ChunkedAsyncStream(chunks, hang_after=True),
            )
        if method == "notifications/initialized":
            return httpx.Response(204)
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            json={
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {
                    "tools": [
                        {
                            "name": "ping",
                            "description": "ok",
                            "inputSchema": {"type": "object"},
                        }
                    ]
                },
            },
        )

    client = McpClientManager(
        policy=policy,
        resolver=resolver,
        transport=httpx.MockTransport(_handler),
    )
    row = McpServerRow(
        server_id="mcp_crlf",
        name="CRLF SSE",
        endpoint_url="https://mcp.example.com/mcp",
        timeout_s=2.0,
        created_at=_T0,
        updated_at=_T0,
    )
    t0 = time.monotonic()
    tools = await client.discover_tools(row)
    assert time.monotonic() - t0 < 1.5
    assert [t.name for t in tools] == ["ping"]


async def test_sse_incremental_utf8_decodes_split_turkish_characters_losslessly() -> None:
    """I1: 1-byte SSE chunks splitting multi-byte Turkish UTF-8 never produce U+FFFD."""
    turkish_desc = "Burs çağrısı: Öğrenci ödenekleri şubat 2027 (İĞÜŞÖÇ ığüşöç)"
    policy = FetchPolicy()
    resolver = _StubDNSResolver({"mcp.example.com": ["93.184.216.34"]})

    def _handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        method = payload.get("method")
        if method == "initialize":
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json"},
                json={"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-03-26"}},
            )
        if method == "notifications/initialized":
            return httpx.Response(204)
        sse_bytes = (
            "data: "
            + json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {
                        "tools": [
                            {
                                "name": "turkish_tool",
                                "description": turkish_desc,
                                "inputSchema": {"type": "object"},
                            }
                        ]
                    },
                },
                ensure_ascii=False,
            )
            + "\r\n\r\n"
        ).encode("utf-8")
        # Deliver 1 byte at a time so every multi-byte UTF-8 char and \r\n is split!
        byte_chunks = [bytes([b]) for b in sse_bytes]
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            stream=_ChunkedAsyncStream(byte_chunks, hang_after=True),
        )

    client = McpClientManager(
        policy=policy,
        resolver=resolver,
        transport=httpx.MockTransport(_handler),
    )
    row = McpServerRow(
        server_id="mcp_utf8",
        name="UTF8 SSE",
        endpoint_url="https://mcp.example.com/mcp",
        timeout_s=3.0,
        created_at=_T0,
        updated_at=_T0,
    )
    tools = await client.discover_tools(row)
    assert len(tools) == 1
    assert tools[0].description == turkish_desc
    assert "\ufffd" not in tools[0].description
