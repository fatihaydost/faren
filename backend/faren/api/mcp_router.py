"""FastAPI router for M6a MCP Server Registry, Tool Discovery, and Read-Only Test Execution."""

from __future__ import annotations

from typing import NoReturn

from fastapi import APIRouter, HTTPException, Query, Request

from faren.actions.mcp_client import McpClientError
from faren.actions.models import McpServerRecord
from faren.actions.registry import (
    _UNSET,
    McpPolicyForbiddenError,
    McpServerBusyError,
    McpServerConflictError,
    McpServerNotFoundError,
    McpToolNotFoundError,
    McpValidationError,
    ToolRegistry,
)
from faren.api.dto import (
    McpDiscoveredToolDTO,
    McpServerCreateRequest,
    McpServerDeleteResponse,
    McpServerDiscoverRequest,
    McpServerDTO,
    McpServersListResponse,
    McpServerUpdateRequest,
    McpToolCallDTO,
    McpToolCallsListResponse,
    McpToolTestRequest,
)
from faren.storage.repositories import McpToolCallRow


def _require_tool_registry(request: Request) -> ToolRegistry:
    registry = getattr(request.app.state, "tool_registry", None)
    if not isinstance(registry, ToolRegistry):
        raise HTTPException(status_code=503, detail="MCP ToolRegistry is not initialized")
    return registry


def _record_to_dto(record: McpServerRecord) -> McpServerDTO:
    return McpServerDTO(
        server_id=record.server_id,
        name=record.name,
        transport=record.transport,
        endpoint_url=record.endpoint_url,
        auth_secret_name=record.auth_secret_name,
        auth_header_name=record.auth_header_name,
        auth_prefix=record.auth_prefix,
        enabled=record.enabled,
        timeout_s=record.timeout_s,
        discovered_tools=[
            McpDiscoveredToolDTO(
                name=tool.name,
                description=tool.description,
                input_schema=dict(tool.input_schema),
                read_only_hint=tool.read_only_hint,
            )
            for tool in record.discovered_tools
        ],
        tool_policies=dict(record.tool_policies),
        last_discovered_at=record.last_discovered_at,
        last_error=record.last_error,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _call_to_dto(row: McpToolCallRow) -> McpToolCallDTO:
    return McpToolCallDTO(
        call_id=row.call_id,
        server_id=row.server_id,
        tool_name=row.tool_name,
        invocation_kind=row.invocation_kind,
        args_json=row.args_json,
        status=row.status,
        result_preview=row.result_preview,
        error_message=row.error_message,
        duration_ms=row.duration_ms,
        created_at=row.created_at,
    )


def _raise_http_for_registry_error(exc: Exception) -> NoReturn:
    if isinstance(exc, (McpServerNotFoundError, McpToolNotFoundError)):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, McpPolicyForbiddenError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, (McpServerConflictError, McpServerBusyError)):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, McpValidationError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if isinstance(exc, McpClientError):
        if exc.code == "timeout":
            raise HTTPException(status_code=504, detail=exc.message) from exc
        if exc.code in ("auth_error", "ssrf_blocked"):
            raise HTTPException(status_code=422, detail=exc.message) from exc
        raise HTTPException(status_code=502, detail=exc.message) from exc
    raise exc


def create_mcp_router() -> APIRouter:
    """Create the ``/api/mcp-servers`` router."""
    router = APIRouter(prefix="/api/mcp-servers", tags=["mcp"])

    @router.get("", response_model=McpServersListResponse)
    async def list_mcp_servers(request: Request) -> McpServersListResponse:
        registry = _require_tool_registry(request)
        servers = await registry.list_servers()
        return McpServersListResponse(items=[_record_to_dto(item) for item in servers])

    @router.post("", response_model=McpServerDTO, status_code=201)
    async def create_mcp_server(
        payload: McpServerCreateRequest,
        request: Request,
    ) -> McpServerDTO:
        registry = _require_tool_registry(request)
        try:
            created = await registry.create_server(
                name=payload.name,
                endpoint_url=payload.endpoint_url,
                transport=payload.transport,
                auth_secret_name=payload.auth_secret_name,
                auth_header_name=payload.auth_header_name,
                auth_prefix=payload.auth_prefix,
                enabled=payload.enabled,
                timeout_s=payload.timeout_s,
            )
        except Exception as exc:
            _raise_http_for_registry_error(exc)
        return _record_to_dto(created)

    @router.get("/{server_id}", response_model=McpServerDTO)
    async def get_mcp_server(server_id: str, request: Request) -> McpServerDTO:
        registry = _require_tool_registry(request)
        try:
            server = await registry.get_server(server_id)
        except Exception as exc:
            _raise_http_for_registry_error(exc)
        return _record_to_dto(server)

    @router.put("/{server_id}", response_model=McpServerDTO)
    async def update_mcp_server(
        server_id: str,
        payload: McpServerUpdateRequest,
        request: Request,
    ) -> McpServerDTO:
        registry = _require_tool_registry(request)
        fields = payload.model_fields_set
        try:
            updated = await registry.update_server(
                server_id,
                name=payload.name if "name" in fields and payload.name is not None else _UNSET,
                endpoint_url=(
                    payload.endpoint_url
                    if "endpoint_url" in fields and payload.endpoint_url is not None
                    else _UNSET
                ),
                auth_secret_name=(
                    payload.auth_secret_name if "auth_secret_name" in fields else _UNSET
                ),
                auth_header_name=(
                    payload.auth_header_name
                    if "auth_header_name" in fields and payload.auth_header_name is not None
                    else _UNSET
                ),
                auth_prefix=(
                    payload.auth_prefix
                    if "auth_prefix" in fields and payload.auth_prefix is not None
                    else _UNSET
                ),
                enabled=(
                    payload.enabled
                    if "enabled" in fields and payload.enabled is not None
                    else _UNSET
                ),
                timeout_s=(
                    payload.timeout_s
                    if "timeout_s" in fields and payload.timeout_s is not None
                    else _UNSET
                ),
                tool_policies=payload.tool_policies if "tool_policies" in fields else _UNSET,
            )
        except Exception as exc:
            _raise_http_for_registry_error(exc)
        return _record_to_dto(updated)

    @router.delete("/{server_id}", response_model=McpServerDeleteResponse)
    async def delete_mcp_server(server_id: str, request: Request) -> McpServerDeleteResponse:
        registry = _require_tool_registry(request)
        try:
            await registry.delete_server(server_id)
        except Exception as exc:
            _raise_http_for_registry_error(exc)
        return McpServerDeleteResponse(deleted=True, server_id=server_id)

    @router.post("/{server_id}/discover", response_model=McpServerDTO)
    async def discover_mcp_server_tools(
        server_id: str,
        body: McpServerDiscoverRequest,
        request: Request,
    ) -> McpServerDTO:
        _ = body
        registry = _require_tool_registry(request)
        try:
            updated = await registry.discover_server_tools(server_id)
        except Exception as exc:
            _raise_http_for_registry_error(exc)
        return _record_to_dto(updated)

    @router.post("/{server_id}/tools/{tool_name}/test", response_model=McpToolCallDTO)
    async def test_mcp_tool(
        server_id: str,
        tool_name: str,
        payload: McpToolTestRequest,
        request: Request,
    ) -> McpToolCallDTO:
        registry = _require_tool_registry(request)
        try:
            call = await registry.test_tool(
                server_id,
                tool_name=tool_name,
                arguments=payload.arguments,
            )
        except Exception as exc:
            _raise_http_for_registry_error(exc)
        return _call_to_dto(call)

    @router.get("/{server_id}/calls", response_model=McpToolCallsListResponse)
    async def list_mcp_tool_calls(
        server_id: str,
        request: Request,
        limit: int = Query(default=25, ge=1, le=100),
    ) -> McpToolCallsListResponse:
        registry = _require_tool_registry(request)
        try:
            calls = await registry.list_tool_calls(server_id, limit=limit)
        except Exception as exc:
            _raise_http_for_registry_error(exc)
        return McpToolCallsListResponse(
            server_id=server_id,
            items=[_call_to_dto(call) for call in calls],
        )

    return router


__all__ = ["create_mcp_router"]
