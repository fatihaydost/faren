"""MCP ToolRegistry with per-server locking, transactional secret checks, and default-deny (M6a)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, cast

from faren.actions.mcp_client import McpClientError, McpClientManager
from faren.actions.models import (
    MCP_MAX_SERVER_NAME_LEN,
    MCP_SERVER_LAST_ERROR_MAX_CHARS,
    MCP_TOOL_CALL_ERROR_MAX_BYTES,
    VALID_MCP_TOOL_POLICIES,
    McpDiscoveredTool,
    McpServerRecord,
    McpTransport,
    redact_and_truncate_chars,
    redact_and_truncate_utf8,
    serialize_bounded_redacted_args,
    validate_mcp_auth_header_name,
    validate_mcp_auth_prefix,
    validate_mcp_endpoint_url_static,
    validate_mcp_tool_name,
    validate_timeout_s,
)
from faren.fetch.ssrf import FetchPolicy
from faren.ids import new_ulid
from faren.storage.db import Database
from faren.storage.repositories import (
    AuditLogRepository,
    McpServerNameConflictError,
    McpServerRepository,
    McpServerRow,
    McpToolCallRepository,
    McpToolCallRow,
    McpToolPolicy,
)
from faren.storage.secrets import (
    MCP_SECRET_KINDS,
    extract_url_canonical_host,
    is_mcp_auth_header_compatible_with_kind,
    validate_secret_kind,
    validate_secret_name,
)
from faren.time import validate_utc_datetime

_UNSET: object = object()


class McpRegistryError(Exception):
    """Base domain error for ``ToolRegistry`` operations."""


class McpServerNotFoundError(McpRegistryError):
    """Raised when an MCP server ID does not exist (404)."""


class McpToolNotFoundError(McpRegistryError):
    """Raised when a requested tool name has not been discovered on the server (404)."""


class McpServerConflictError(McpRegistryError):
    """Raised on duplicate server name or concurrent endpoint modification (409)."""


class McpServerBusyError(McpRegistryError):
    """Raised when a per-server lock is already held by another in-flight operation (409)."""


class McpValidationError(McpRegistryError):
    """Raised on invalid MCP server config, SSRF URL, secret binding, or policy input (422)."""


class McpPolicyForbiddenError(McpRegistryError):
    """Raised when tool execution is blocked by server disabled state or default-deny policy."""


class McpServerLockRegistry:
    """Non-blocking per-server ``asyncio.Lock`` registry matching ``SourceLockRegistry`` (C2)."""

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}

    def _get_lock(self, server_id: str) -> asyncio.Lock:
        lock = self._locks.get(server_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[server_id] = lock
        return lock

    @asynccontextmanager
    async def acquire(self, server_id: str) -> AsyncIterator[None]:
        """Acquire non-blocking per-server lock or immediately raise ``McpServerBusyError``."""
        lock = self._get_lock(server_id)
        if lock.locked():
            raise McpServerBusyError(
                f"Another operation is already in progress for MCP server {server_id!r}"
            )
        async with lock:
            yield


def _validate_server_name(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise McpValidationError("MCP server name must not be empty")
    cleaned = name.strip()
    if len(cleaned) > MCP_MAX_SERVER_NAME_LEN:
        raise McpValidationError(
            f"MCP server name exceeds maximum length ({MCP_MAX_SERVER_NAME_LEN} characters)"
        )
    if "\r" in cleaned or "\n" in cleaned or "\x00" in cleaned:
        raise McpValidationError("MCP server name must not contain control characters")
    return cleaned


def _validate_mcp_secret_binding_in_tx(
    conn: sqlite3.Connection,
    *,
    endpoint_url: str,
    auth_secret_name: str | None,
    auth_header_name: str,
    auth_prefix: str,
) -> tuple[str | None, str, str]:
    """Validate MCP auth binding atomically inside the committing SQLite transaction (C1/M2)."""
    try:
        clean_header = validate_mcp_auth_header_name(auth_header_name)
        clean_prefix = validate_mcp_auth_prefix(auth_prefix)
    except ValueError as exc:
        raise McpValidationError(str(exc)) from exc

    if auth_secret_name is None:
        if clean_prefix:
            raise McpValidationError(
                "auth_prefix must be empty when auth_secret_name is not configured"
            )
        return None, clean_header, ""

    try:
        clean_secret_name = validate_secret_name(auth_secret_name)
    except Exception as exc:
        raise McpValidationError(str(exc)) from exc

    row = conn.execute(
        "SELECT kind, allowed_domains_json FROM secrets WHERE name = ?",
        (clean_secret_name,),
    ).fetchone()
    if row is None:
        raise McpValidationError(f"Referenced secret {clean_secret_name!r} does not exist")

    try:
        secret_kind = validate_secret_kind(str(row["kind"]))
    except Exception as exc:
        raise McpValidationError(str(exc)) from exc

    if secret_kind not in MCP_SECRET_KINDS:
        raise McpValidationError(
            f"Secret {clean_secret_name!r} has kind={secret_kind!r}, which is not permitted for "
            "MCP server auth (expected 'header' or 'mcp_token')"
        )
    if not is_mcp_auth_header_compatible_with_kind(clean_header, secret_kind):
        raise McpValidationError(
            f"HTTP header {clean_header!r} is incompatible with MCP secret kind={secret_kind!r}"
        )

    allowed_domains = frozenset(str(d) for d in json.loads(str(row["allowed_domains_json"])))
    endpoint_host = extract_url_canonical_host(endpoint_url)
    if endpoint_host not in allowed_domains:
        raise McpValidationError(
            f"Secret {clean_secret_name!r} is not authorized for MCP host {endpoint_host!r} "
            f"(allowed_domains={sorted(allowed_domains)!r})"
        )
    return clean_secret_name, clean_header, clean_prefix


def _parse_discovered_tools(raw_json: str) -> list[McpDiscoveredTool]:
    parsed = json.loads(raw_json)
    if not isinstance(parsed, list):
        return []
    return [McpDiscoveredTool.model_validate(item) for item in parsed if isinstance(item, dict)]


def _parse_tool_policies(raw_json: str) -> dict[str, McpToolPolicy]:
    parsed = json.loads(raw_json)
    if not isinstance(parsed, dict):
        return {}
    result: dict[str, McpToolPolicy] = {}
    for k, v in parsed.items():
        if isinstance(k, str) and v in VALID_MCP_TOOL_POLICIES:
            result[k] = cast(McpToolPolicy, v)
    return result


class ToolRegistry:
    """Authoritative manager for MCP servers, default-deny policies, discovery, and safe tests."""

    def __init__(
        self,
        *,
        db: Database,
        client: McpClientManager,
        policy: FetchPolicy,
        self_bind_port: int | None = None,
        secrets_provider: Callable[[], Iterable[str]] | None = None,
        locks: McpServerLockRegistry | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = db
        self._client = client
        self._policy = policy
        self._self_bind_port = self_bind_port
        self._secrets_provider = secrets_provider
        self._locks = locks if locks is not None else McpServerLockRegistry()
        self._clock = clock if clock is not None else (lambda: datetime.now(UTC))

    def _now(self) -> datetime:
        return validate_utc_datetime(self._clock())

    def _active_secrets(self) -> tuple[str, ...]:
        if self._secrets_provider is None:
            return ()
        try:
            return tuple(s for s in self._secrets_provider() if s)
        except Exception:
            return ()

    async def list_servers(self) -> list[McpServerRecord]:
        """Return all registered MCP servers ordered by name."""
        rows = await self._db.run(McpServerRepository.list_all)
        return [McpServerRecord.from_row(row) for row in rows]

    async def get_server(self, server_id: str) -> McpServerRecord:
        """Return one MCP server by ID or raise ``McpServerNotFoundError``."""
        row = await self._db.run(lambda conn: McpServerRepository.get(conn, server_id))
        if row is None:
            raise McpServerNotFoundError(f"MCP server {server_id!r} was not found")
        return McpServerRecord.from_row(row)

    async def create_server(
        self,
        *,
        name: str,
        endpoint_url: str,
        transport: McpTransport = "streamable_http",
        auth_secret_name: str | None = None,
        auth_header_name: str = "Authorization",
        auth_prefix: str = "",
        enabled: bool = True,
        timeout_s: float = 15.0,
    ) -> McpServerRecord:
        """Validate and persist a new remote Streamable HTTP MCP server."""
        if transport != "streamable_http":
            raise McpValidationError(
                f"Unsupported transport {transport!r}; only 'streamable_http' is permitted"
            )
        clean_name = _validate_server_name(name)
        try:
            clean_url = validate_mcp_endpoint_url_static(
                endpoint_url,
                policy=self._policy,
                self_bind_port=self._self_bind_port,
            )
            clean_timeout = validate_timeout_s(timeout_s)
        except ValueError as exc:
            raise McpValidationError(str(exc)) from exc

        now = self._now()
        server_id = f"mcp_{new_ulid(int(now.timestamp() * 1000))}"
        active_secrets = self._active_secrets()

        def _tx(conn: sqlite3.Connection) -> McpServerRow:
            clean_secret, clean_header, clean_prefix = _validate_mcp_secret_binding_in_tx(
                conn,
                endpoint_url=clean_url,
                auth_secret_name=auth_secret_name,
                auth_header_name=auth_header_name,
                auth_prefix=auth_prefix,
            )
            row = McpServerRow(
                server_id=server_id,
                name=clean_name,
                transport="streamable_http",
                endpoint_url=clean_url,
                auth_secret_name=clean_secret,
                auth_header_name=clean_header,
                auth_prefix=clean_prefix,
                enabled=bool(enabled),
                timeout_s=clean_timeout,
                discovered_tools_json="[]",
                tool_policies_json="{}",
                last_discovered_at=None,
                last_error=None,
                created_at=now,
                updated_at=now,
            )
            created = McpServerRepository.create(conn, row)
            AuditLogRepository.insert(
                conn,
                actor="user",
                action="mcp_server.created",
                resource_type="mcp_server",
                resource_id=server_id,
                detail={
                    "name": clean_name,
                    "transport": "streamable_http",
                    "endpoint_host": extract_url_canonical_host(clean_url),
                    "enabled": bool(enabled),
                    "has_auth_secret": clean_secret is not None,
                },
                created_at=now,
                secrets=active_secrets,
            )
            return created

        try:
            created_row = await self._db.run(_tx)
        except McpServerNameConflictError as exc:
            raise McpServerConflictError(str(exc)) from exc
        return McpServerRecord.from_row(created_row)

    async def update_server(
        self,
        server_id: str,
        *,
        name: str | object = _UNSET,
        endpoint_url: str | object = _UNSET,
        auth_secret_name: str | None | object = _UNSET,
        auth_header_name: str | object = _UNSET,
        auth_prefix: str | object = _UNSET,
        enabled: bool | object = _UNSET,
        timeout_s: float | object = _UNSET,
        tool_policies: Mapping[str, McpToolPolicy] | None | object = _UNSET,
    ) -> McpServerRecord:
        """Atomically update an MCP server; changing ``endpoint_url`` resets tools & policies."""
        async with self._locks.acquire(server_id):
            now = self._now()
            active_secrets = self._active_secrets()

            def _tx(conn: sqlite3.Connection) -> McpServerRow:
                existing = McpServerRepository.get(conn, server_id)
                if existing is None:
                    raise McpServerNotFoundError(f"MCP server {server_id!r} was not found")

                eff_name = (
                    _validate_server_name(cast(str, name)) if name is not _UNSET else existing.name
                )
                eff_url = (
                    cast(str, endpoint_url) if endpoint_url is not _UNSET else existing.endpoint_url
                )
                try:
                    eff_url = validate_mcp_endpoint_url_static(
                        eff_url,
                        policy=self._policy,
                        self_bind_port=self._self_bind_port,
                    )
                    eff_timeout = (
                        validate_timeout_s(cast(float, timeout_s))
                        if timeout_s is not _UNSET
                        else existing.timeout_s
                    )
                except ValueError as exc:
                    raise McpValidationError(str(exc)) from exc

                eff_secret_in = (
                    cast(str | None, auth_secret_name)
                    if auth_secret_name is not _UNSET
                    else existing.auth_secret_name
                )
                eff_header_in = (
                    cast(str, auth_header_name)
                    if auth_header_name is not _UNSET
                    else existing.auth_header_name
                )
                if auth_prefix is not _UNSET:
                    eff_prefix_in = cast(str, auth_prefix)
                elif auth_secret_name is not _UNSET and eff_secret_in is None:
                    # Clearing auth_secret_name automatically clears auth_prefix (r1).
                    eff_prefix_in = ""
                else:
                    eff_prefix_in = existing.auth_prefix

                clean_secret, clean_header, clean_prefix = _validate_mcp_secret_binding_in_tx(
                    conn,
                    endpoint_url=eff_url,
                    auth_secret_name=eff_secret_in,
                    auth_header_name=eff_header_in,
                    auth_prefix=eff_prefix_in,
                )
                eff_enabled = (
                    bool(cast(bool, enabled)) if enabled is not _UNSET else existing.enabled
                )

                endpoint_changed = eff_url != existing.endpoint_url
                if endpoint_changed:
                    if tool_policies is not _UNSET and tool_policies is not None:
                        requested_policies = cast(Mapping[str, McpToolPolicy], tool_policies)
                        if len(requested_policies) > 0:
                            raise McpValidationError(
                                "Cannot set non-empty tool_policies in the same update that "
                                "changes endpoint_url (tools reset to empty/default-deny)"
                            )
                    eff_tools_json = "[]"
                    eff_policies_json = "{}"
                    eff_last_discovered = None
                    eff_last_error = None
                else:
                    eff_tools_json = existing.discovered_tools_json
                    eff_last_discovered = existing.last_discovered_at
                    eff_last_error = existing.last_error
                    if tool_policies is not _UNSET and tool_policies is not None:
                        requested_policies = cast(Mapping[str, McpToolPolicy], tool_policies)
                        current_tools = _parse_discovered_tools(existing.discovered_tools_json)
                        known_names = {tool.name for tool in current_tools}
                        unknown_keys = sorted(set(requested_policies.keys()) - known_names)
                        if unknown_keys:
                            raise McpValidationError(
                                f"Unknown tool name(s) in tool_policies: {', '.join(unknown_keys)}"
                            )
                        current_policies = _parse_tool_policies(existing.tool_policies_json)
                        merged_policies: dict[str, McpToolPolicy] = {}
                        for tool in current_tools:
                            if tool.name in requested_policies:
                                val = requested_policies[tool.name]
                                if val not in VALID_MCP_TOOL_POLICIES:
                                    raise McpValidationError(
                                        f"Invalid policy {val!r} for tool {tool.name!r}"
                                    )
                                merged_policies[tool.name] = val
                            else:
                                merged_policies[tool.name] = current_policies.get(
                                    tool.name, "disabled"
                                )
                        eff_policies_json = json.dumps(
                            merged_policies, ensure_ascii=False, sort_keys=True
                        )
                    else:
                        eff_policies_json = existing.tool_policies_json

                updated_row = McpServerRow(
                    server_id=existing.server_id,
                    name=eff_name,
                    transport=existing.transport,
                    endpoint_url=eff_url,
                    auth_secret_name=clean_secret,
                    auth_header_name=clean_header,
                    auth_prefix=clean_prefix,
                    enabled=eff_enabled,
                    timeout_s=eff_timeout,
                    discovered_tools_json=eff_tools_json,
                    tool_policies_json=eff_policies_json,
                    last_discovered_at=eff_last_discovered,
                    last_error=eff_last_error,
                    created_at=existing.created_at,
                    updated_at=now,
                )
                saved = McpServerRepository.update(conn, updated_row)
                AuditLogRepository.insert(
                    conn,
                    actor="user",
                    action="mcp_server.updated",
                    resource_type="mcp_server",
                    resource_id=server_id,
                    detail={
                        "name": eff_name,
                        "endpoint_changed": endpoint_changed,
                        "enabled": eff_enabled,
                        "policies_updated": tool_policies is not _UNSET
                        and tool_policies is not None,
                    },
                    created_at=now,
                    secrets=active_secrets,
                )
                return saved

            try:
                saved_row = await self._db.run(_tx)
            except McpServerNameConflictError as exc:
                raise McpServerConflictError(str(exc)) from exc
            return McpServerRecord.from_row(saved_row)

    async def delete_server(self, server_id: str) -> None:
        """Delete an MCP server (cascading ``mcp_tool_calls``) under per-server lock."""
        async with self._locks.acquire(server_id):
            now = self._now()
            active_secrets = self._active_secrets()

            def _tx(conn: sqlite3.Connection) -> None:
                existing = McpServerRepository.get(conn, server_id)
                if existing is None:
                    raise McpServerNotFoundError(f"MCP server {server_id!r} was not found")
                McpServerRepository.delete(conn, server_id)
                AuditLogRepository.insert(
                    conn,
                    actor="user",
                    action="mcp_server.deleted",
                    resource_type="mcp_server",
                    resource_id=server_id,
                    detail={"name": existing.name},
                    created_at=now,
                    secrets=active_secrets,
                )

            await self._db.run(_tx)

    async def discover_server_tools(self, server_id: str) -> McpServerRecord:
        """Discover remote MCP tools (permitted on disabled servers), defaulting new tools off."""
        async with self._locks.acquire(server_id):
            pre_row = await self._db.run(lambda conn: McpServerRepository.get(conn, server_id))
            if pre_row is None:
                raise McpServerNotFoundError(f"MCP server {server_id!r} was not found")

            try:
                discovered_tools = await self._client.discover_tools(pre_row)
            except McpClientError as exc:
                now = self._now()
                active_secrets = self._active_secrets()
                exc_code = exc.code
                bounded_error = redact_and_truncate_chars(
                    exc.message,
                    max_chars=MCP_SERVER_LAST_ERROR_MAX_CHARS,
                    secrets=active_secrets,
                )

                def _fail_tx(conn: sqlite3.Connection) -> None:
                    current = McpServerRepository.get(conn, server_id)
                    if current is None:
                        raise McpServerNotFoundError(f"MCP server {server_id!r} was not found")
                    if current.endpoint_url != pre_row.endpoint_url:
                        raise McpServerConflictError(
                            "MCP server endpoint_url changed during discovery"
                        )
                    updated = current.model_copy(
                        update={
                            "last_error": bounded_error,
                            "updated_at": now,
                        }
                    )
                    McpServerRepository.update(conn, updated)
                    AuditLogRepository.insert(
                        conn,
                        actor="user",
                        action="mcp_server.discover_failed",
                        resource_type="mcp_server",
                        resource_id=server_id,
                        detail={"code": exc_code, "error": bounded_error},
                        created_at=now,
                        secrets=active_secrets,
                    )

                await self._db.run(_fail_tx)
                raise

            now = self._now()
            active_secrets = self._active_secrets()
            tools_json = json.dumps(
                [tool.model_dump() for tool in discovered_tools],
                ensure_ascii=False,
                separators=(",", ":"),
            )

            def _commit_tx(conn: sqlite3.Connection) -> McpServerRow:
                current = McpServerRepository.get(conn, server_id)
                if current is None:
                    raise McpServerNotFoundError(f"MCP server {server_id!r} was not found")
                if current.endpoint_url != pre_row.endpoint_url:
                    raise McpServerConflictError("MCP server endpoint_url changed during discovery")
                existing_policies = _parse_tool_policies(current.tool_policies_json)
                # Default-deny: keep existing policy ONLY for tools still present; new tools MUST
                # start as 'disabled' regardless of server readOnlyHint; prune removed tools (C2).
                merged_policies: dict[str, McpToolPolicy] = {
                    tool.name: existing_policies.get(tool.name, "disabled")
                    for tool in discovered_tools
                }
                policies_json = json.dumps(merged_policies, ensure_ascii=False, sort_keys=True)
                updated = current.model_copy(
                    update={
                        "discovered_tools_json": tools_json,
                        "tool_policies_json": policies_json,
                        "last_discovered_at": now,
                        "last_error": None,
                        "updated_at": now,
                    }
                )
                saved = McpServerRepository.update(conn, updated)
                AuditLogRepository.insert(
                    conn,
                    actor="user",
                    action="mcp_server.discovered",
                    resource_type="mcp_server",
                    resource_id=server_id,
                    detail={"tool_count": len(discovered_tools)},
                    created_at=now,
                    secrets=active_secrets,
                )
                return saved

            saved_row = await self._db.run(_commit_tx)
            return McpServerRecord.from_row(saved_row)

    async def test_tool(
        self,
        server_id: str,
        *,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> McpToolCallRow:
        """Invoke a discovered ``read_only`` tool on an enabled server and persist call audit."""
        try:
            clean_tool_name = validate_mcp_tool_name(tool_name)
        except ValueError as exc:
            raise McpValidationError(str(exc)) from exc

        active_secrets = self._active_secrets()
        try:
            bounded_args_json = serialize_bounded_redacted_args(
                arguments,
                secrets=active_secrets,
            )
        except ValueError as exc:
            raise McpValidationError(str(exc)) from exc

        async with self._locks.acquire(server_id):
            server_row = await self._db.run(lambda conn: McpServerRepository.get(conn, server_id))
            if server_row is None:
                raise McpServerNotFoundError(f"MCP server {server_id!r} was not found")

            record = McpServerRecord.from_row(server_row)
            known_names = {tool.name for tool in record.discovered_tools}
            if clean_tool_name not in known_names:
                raise McpToolNotFoundError(
                    f"Tool {clean_tool_name!r} has not been discovered on MCP server {server_id!r}"
                )

            effective_policy: McpToolPolicy = record.tool_policies.get(clean_tool_name, "disabled")
            block_reason: str | None = None
            if not record.enabled:
                block_reason = (
                    f"MCP server {server_id!r} is disabled; enable the server before testing tools"
                )
            elif effective_policy != "read_only":
                block_reason = (
                    f"Tool {clean_tool_name!r} has policy={effective_policy!r}; only 'read_only' "
                    "tools can be tested directly"
                )

            if block_reason is not None:
                now = self._now()
                call_id = f"mc_{new_ulid(int(now.timestamp() * 1000))}"
                bounded_block_err = redact_and_truncate_utf8(
                    block_reason,
                    max_bytes=MCP_TOOL_CALL_ERROR_MAX_BYTES,
                    secrets=active_secrets,
                )

                def _record_blocked(conn: sqlite3.Connection) -> None:
                    McpToolCallRepository.insert(
                        conn,
                        McpToolCallRow(
                            call_id=call_id,
                            server_id=server_id,
                            tool_name=clean_tool_name,
                            invocation_kind="test",
                            args_json=bounded_args_json,
                            status="blocked",
                            result_preview=None,
                            error_message=bounded_block_err,
                            duration_ms=0,
                            created_at=now,
                        ),
                    )
                    AuditLogRepository.insert(
                        conn,
                        actor="user",
                        action="mcp_tool.test_blocked",
                        resource_type="mcp_server",
                        resource_id=server_id,
                        detail={
                            "tool_name": clean_tool_name,
                            "policy": effective_policy,
                            "enabled": record.enabled,
                        },
                        created_at=now,
                        secrets=active_secrets,
                    )

                await self._db.run(_record_blocked)
                raise McpPolicyForbiddenError(block_reason)

            output = await self._client.call_tool(
                server_row,
                tool_name=clean_tool_name,
                arguments=arguments,
            )

            now = self._now()
            call_id = f"mc_{new_ulid(int(now.timestamp() * 1000))}"
            fresh_secrets = self._active_secrets()

            def _record_call(conn: sqlite3.Connection) -> McpToolCallRow:
                if McpServerRepository.get(conn, server_id) is None:
                    raise McpServerNotFoundError(f"MCP server {server_id!r} was not found")
                call_row = McpToolCallRow(
                    call_id=call_id,
                    server_id=server_id,
                    tool_name=clean_tool_name,
                    invocation_kind="test",
                    args_json=bounded_args_json,
                    status=output.status,
                    result_preview=output.result_preview,
                    error_message=output.error_message,
                    duration_ms=output.duration_ms,
                    created_at=now,
                )
                saved_call = McpToolCallRepository.insert(conn, call_row)
                AuditLogRepository.insert(
                    conn,
                    actor="user",
                    action="mcp_tool.tested",
                    resource_type="mcp_server",
                    resource_id=server_id,
                    detail={
                        "call_id": call_id,
                        "tool_name": clean_tool_name,
                        "status": output.status,
                        "duration_ms": output.duration_ms,
                    },
                    created_at=now,
                    secrets=fresh_secrets,
                )
                return saved_call

            return await self._db.run(_record_call)

    async def list_tool_calls(
        self,
        server_id: str,
        *,
        limit: int = 25,
    ) -> list[McpToolCallRow]:
        """Return newest-first bounded tool call history for ``server_id`` (``limit`` 1..100)."""
        if isinstance(limit, bool) or limit < 1 or limit > 100:
            raise McpValidationError("limit must be an integer between 1 and 100")

        def _tx(conn: sqlite3.Connection) -> list[McpToolCallRow]:
            if McpServerRepository.get(conn, server_id) is None:
                raise McpServerNotFoundError(f"MCP server {server_id!r} was not found")
            return McpToolCallRepository.list_for_server(conn, server_id, limit=limit)

        return await self._db.run(_tx)


__all__ = [
    "McpPolicyForbiddenError",
    "McpRegistryError",
    "McpServerBusyError",
    "McpServerConflictError",
    "McpServerLockRegistry",
    "McpServerNotFoundError",
    "McpToolNotFoundError",
    "McpValidationError",
    "ToolRegistry",
]
