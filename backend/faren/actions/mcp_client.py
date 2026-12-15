"""Safe zero-dependency Streamable HTTP MCP JSON-RPC 2.0 client over pinned-IP SSRF httpx (M6a)."""

from __future__ import annotations

import asyncio
import codecs
import json
import ssl
import time
from collections.abc import Callable, Iterable
from ipaddress import ip_address
from typing import Any, Literal, cast

import httpx

from faren import __version__
from faren.actions.models import (
    MCP_DISCOVERED_TOOLS_MAX_BYTES,
    MCP_MAX_DISCOVERED_TOOLS,
    MCP_MAX_LIST_PAGES,
    MCP_MAX_RESPONSE_BYTES,
    MCP_PROTOCOL_VERSION,
    MCP_TOOL_CALL_ERROR_MAX_BYTES,
    MCP_TOOL_CALL_RESULT_MAX_BYTES,
    MCP_TOOL_DESCRIPTION_MAX_CHARS,
    MCP_TOOL_SCHEMA_MAX_BYTES,
    McpDiscoveredTool,
    McpToolExecutionOutput,
    redact_and_truncate_chars,
    redact_and_truncate_utf8,
    validate_mcp_auth_header_name,
    validate_mcp_auth_prefix,
    validate_mcp_session_id,
    validate_mcp_tool_name,
)
from faren.fetch.http_fetcher import (
    _BorrowedAsyncTransport,
    _build_pinned_url,
    _parse_content_length,
)
from faren.fetch.ssrf import (
    DNSResolver,
    FetchPolicy,
    ResolvedTarget,
    SSRFBlockedError,
    SystemDNSResolver,
    _is_plain_loopback,
    validate_and_resolve_url,
)
from faren.storage.repositories import McpServerRow
from faren.storage.secrets import MCP_SECRET_KINDS, SecretResolver

McpClientErrorCode = Literal[
    "ssrf_blocked",
    "auth_error",
    "redirect_blocked",
    "http_error",
    "protocol_error",
    "response_too_large",
    "timeout",
    "transport_error",
]

_REDIRECT_STATUS_CODES: frozenset[int] = frozenset({301, 302, 303, 307, 308})
_ACCEPTED_NOTIFICATION_STATUSES: frozenset[int] = frozenset({200, 202, 204})


class McpClientError(Exception):
    """Structured error raised when an MCP Streamable HTTP operation fails safely."""

    def __init__(self, code: McpClientErrorCode, message: str) -> None:
        self.code: McpClientErrorCode = code
        self.message: str = message
        super().__init__(f"{code}: {message}")


def _extract_media_type(content_type: str | None) -> str:
    if not content_type:
        return ""
    return content_type.split(";", 1)[0].strip().lower()


def _has_forbidden_header_value_chars(value: str) -> bool:
    if "\r" in value or "\n" in value or "\x00" in value:
        return True
    return any((ord(ch) < 0x20 and ch != "\t") or 0x7F <= ord(ch) <= 0x9F for ch in value)


def _is_matching_request_id(candidate: Any, request_id: int) -> bool:
    """Strictly match integer JSON-RPC ``id`` while rejecting booleans (``True == 1``)."""
    return (
        not isinstance(candidate, bool) and isinstance(candidate, int) and candidate == request_id
    )


def _match_jsonrpc_message(payload: Any, request_id: int) -> dict[str, Any] | None:
    """Return the JSON-RPC object matching ``request_id`` from an object or batch list."""
    if isinstance(payload, dict):
        if _is_matching_request_id(payload.get("id"), request_id) and (
            "result" in payload or "error" in payload
        ):
            return cast(dict[str, Any], payload)
        return None
    if isinstance(payload, list):
        for item in payload:
            if (
                isinstance(item, dict)
                and _is_matching_request_id(item.get("id"), request_id)
                and ("result" in item or "error" in item)
            ):
                return cast(dict[str, Any], item)
    return None


def _parse_sse_event_block(block: str) -> str | None:
    """Extract concatenated ``data:`` payload lines from a single SSE event block."""
    data_lines: list[str] = []
    for raw_line in block.split("\n"):
        line = raw_line.rstrip("\r")
        if not line or line.startswith(":"):
            continue
        if line.startswith("data:"):
            value = line[5:]
            if value.startswith(" "):
                value = value[1:]
            data_lines.append(value)
    if not data_lines:
        return None
    return "\n".join(data_lines)


def _format_tool_call_result(result_obj: dict[str, Any]) -> tuple[bool, str]:
    """Extract ``(is_error, preview_text)`` from a JSON-RPC ``tools/call`` result payload."""
    is_error = bool(result_obj.get("isError", False))
    content = result_obj.get("content")
    text_parts: list[str] = []

    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict):
                item_type = item.get("type")
                if item_type == "text" and isinstance(item.get("text"), str):
                    text_parts.append(item["text"])
                else:
                    text_parts.append(json.dumps(item, ensure_ascii=False, separators=(",", ":")))
            elif isinstance(item, str):
                text_parts.append(item)

    if text_parts:
        return is_error, "\n".join(text_parts)

    if "structuredContent" in result_obj and result_obj["structuredContent"] is not None:
        return is_error, json.dumps(
            result_obj["structuredContent"],
            ensure_ascii=False,
            indent=2,
        )

    return is_error, json.dumps(result_obj, ensure_ascii=False, indent=2)


class McpClientManager:
    """Pinned-IP SSRF Streamable HTTP MCP JSON-RPC 2.0 client (M6a M1/M2/C2/C3/m2)."""

    def __init__(
        self,
        *,
        policy: FetchPolicy,
        secret_resolver: SecretResolver | None = None,
        secrets_provider: Callable[[], Iterable[str]] | None = None,
        resolver: DNSResolver | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        verify: ssl.SSLContext | bool = True,
        self_bind_port: int | None = None,
        max_response_bytes: int = MCP_MAX_RESPONSE_BYTES,
    ) -> None:
        self._policy = policy
        self._secret_resolver = secret_resolver
        self._secrets_provider = secrets_provider
        self._resolver: DNSResolver = resolver if resolver is not None else SystemDNSResolver()
        self._transport = transport
        self._verify = verify
        self._self_bind_port = self_bind_port
        self._max_response_bytes = max_response_bytes

    def _collect_secrets(self, extra_secrets: Iterable[str] = ()) -> list[str]:
        collected: list[str] = [s for s in extra_secrets if s]
        if self._secrets_provider is not None:
            try:
                collected.extend(s for s in self._secrets_provider() if s)
            except Exception:
                pass
        return collected

    def _create_client(self, timeout_s: float) -> httpx.AsyncClient:
        timeout = httpx.Timeout(timeout_s)
        transport = (
            _BorrowedAsyncTransport(self._transport) if self._transport is not None else None
        )
        return httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            verify=self._verify,
            transport=transport,
            timeout=timeout,
            limits=httpx.Limits(max_keepalive_connections=0),
        )

    async def _resolve_and_verify_target(self, url: str) -> ResolvedTarget:
        """Resolve pinned IP via SSRF validator and enforce explicit remote HTTPS + self-port."""
        try:
            target = await validate_and_resolve_url(
                url,
                policy=self._policy,
                resolver=self._resolver,
            )
        except SSRFBlockedError as exc:
            raise McpClientError("ssrf_blocked", exc.reason) from exc

        pinned_ip_obj = ip_address(target.pinned_ip)
        is_allowed_loopback = (target.pinned_ip, target.port) in self._policy.dev_loopback_allow
        if (
            _is_plain_loopback(pinned_ip_obj)
            and self._self_bind_port is not None
            and target.port == self._self_bind_port
        ):
            raise McpClientError(
                "ssrf_blocked",
                f"Target port {target.port} matches FarenAI's own loopback port and is blocked",
            )
        if target.scheme != "https" and not is_allowed_loopback:
            raise McpClientError(
                "ssrf_blocked",
                "Remote MCP endpoints must use https:// (plain http:// is blocked outside "
                "configured dev loopback origins)",
            )
        return target

    async def _resolve_auth_header(
        self,
        target: ResolvedTarget,
        *,
        auth_secret_name: str | None,
        auth_header_name: str,
        auth_prefix: str,
    ) -> tuple[dict[str, str], tuple[str, ...]]:
        """Runtime fail-closed auth resolution right before transmitting HTTP headers (C2)."""
        if auth_secret_name is None:
            if auth_prefix:
                raise McpClientError(
                    "auth_error",
                    "auth_prefix cannot be set when auth_secret_name is empty",
                )
            return {}, ()

        try:
            clean_header = validate_mcp_auth_header_name(auth_header_name)
            clean_prefix = validate_mcp_auth_prefix(auth_prefix)
        except ValueError as exc:
            raise McpClientError("auth_error", str(exc)) from exc

        if self._secret_resolver is None:
            raise McpClientError(
                "auth_error",
                "Secret resolver is not configured for authenticated MCP server",
            )

        is_allowed_loopback = (target.pinned_ip, target.port) in self._policy.dev_loopback_allow
        if target.scheme != "https" and not is_allowed_loopback:
            raise McpClientError(
                "auth_error",
                "Authenticated MCP requests require https:// outside configured dev loopback",
            )

        try:
            resolved = await self._secret_resolver.resolve(auth_secret_name)
        except Exception as exc:
            raise McpClientError(
                "auth_error",
                f"Failed to decrypt MCP auth secret {auth_secret_name!r}",
            ) from exc

        if resolved is None:
            raise McpClientError(
                "auth_error",
                f"Referenced MCP auth secret {auth_secret_name!r} was not found",
            )
        if resolved.kind not in MCP_SECRET_KINDS:
            raise McpClientError(
                "auth_error",
                f"Secret {auth_secret_name!r} has kind={resolved.kind!r}, which is not "
                "permitted for MCP server auth (expected 'header' or 'mcp_token')",
            )
        if target.host.lower() not in resolved.allowed_domains:
            raise McpClientError(
                "auth_error",
                f"Secret {auth_secret_name!r} is not authorized for MCP host {target.host!r}",
            )

        header_value = f"{clean_prefix} {resolved.value}" if clean_prefix else resolved.value
        if _has_forbidden_header_value_chars(header_value):
            raise McpClientError(
                "auth_error",
                f"Formatted auth header value for secret {auth_secret_name!r} contains "
                "forbidden control characters",
            )
        return {clean_header: header_value}, (resolved.value, header_value)

    async def _read_bounded_json_response(
        self,
        response: httpx.Response,
        *,
        request_id: int,
    ) -> dict[str, Any]:
        declared_length = _parse_content_length(response.headers.get("content-length"))
        if declared_length is not None and declared_length > self._max_response_bytes:
            raise McpClientError(
                "response_too_large",
                f"MCP response Content-Length {declared_length} exceeds "
                f"{self._max_response_bytes} bytes",
            )

        chunks: list[bytes] = []
        total_bytes = 0
        async for chunk in response.aiter_bytes():
            if response.num_bytes_downloaded > self._max_response_bytes:
                raise McpClientError(
                    "response_too_large",
                    f"MCP raw response exceeded {self._max_response_bytes} bytes",
                )
            total_bytes += len(chunk)
            if total_bytes > self._max_response_bytes:
                raise McpClientError(
                    "response_too_large",
                    f"MCP response exceeded {self._max_response_bytes} bytes",
                )
            chunks.append(chunk)

        raw = b"".join(chunks)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise McpClientError(
                "protocol_error", f"Invalid JSON-RPC response body: {exc}"
            ) from exc

        matched = _match_jsonrpc_message(parsed, request_id)
        if matched is None:
            raise McpClientError(
                "protocol_error",
                f"JSON-RPC response did not contain a result/error matching id={request_id}",
            )
        return matched

    async def _read_bounded_sse_response(
        self,
        response: httpx.Response,
        *,
        request_id: int,
    ) -> dict[str, Any]:
        """Incrementally decode UTF-8 ``text/event-stream`` and stop immediately on ``id``."""
        total_bytes = 0
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        pending_cr = False
        buffer = ""

        def _normalize_sse_piece(piece: str) -> str:
            nonlocal pending_cr
            if not piece:
                return ""
            if pending_cr:
                pending_cr = False
                if piece.startswith("\n"):
                    piece = piece[1:]
                    if not piece:
                        return ""
            normalized = piece.replace("\r\n", "\n")
            if normalized.endswith("\r"):
                pending_cr = True
            return normalized.replace("\r", "\n")

        async for chunk in response.aiter_bytes():
            if response.num_bytes_downloaded > self._max_response_bytes:
                raise McpClientError(
                    "response_too_large",
                    f"MCP SSE stream exceeded {self._max_response_bytes} raw bytes",
                )
            total_bytes += len(chunk)
            if total_bytes > self._max_response_bytes:
                raise McpClientError(
                    "response_too_large",
                    f"MCP SSE stream exceeded {self._max_response_bytes} bytes",
                )
            decoded_piece = decoder.decode(chunk, final=False)
            buffer += _normalize_sse_piece(decoded_piece)

            while "\n\n" in buffer:
                block, buffer = buffer.split("\n\n", 1)
                data_payload = _parse_sse_event_block(block)
                if not data_payload:
                    continue
                try:
                    parsed = json.loads(data_payload)
                except ValueError:
                    continue
                matched = _match_jsonrpc_message(parsed, request_id)
                if matched is not None:
                    return matched

        tail_piece = decoder.decode(b"", final=True)
        if tail_piece:
            buffer += _normalize_sse_piece(tail_piece)

        while "\n\n" in buffer:
            block, buffer = buffer.split("\n\n", 1)
            data_payload = _parse_sse_event_block(block)
            if not data_payload:
                continue
            try:
                parsed = json.loads(data_payload)
            except ValueError:
                continue
            matched = _match_jsonrpc_message(parsed, request_id)
            if matched is not None:
                return matched

        # Handle final unterminated SSE block when the server closes cleanly without trailing \n\n.
        if buffer.strip():
            data_payload = _parse_sse_event_block(buffer)
            if data_payload:
                try:
                    parsed = json.loads(data_payload)
                except ValueError as exc:
                    raise McpClientError(
                        "protocol_error",
                        f"Malformed trailing SSE JSON payload: {exc}",
                    ) from exc
                matched = _match_jsonrpc_message(parsed, request_id)
                if matched is not None:
                    return matched

        raise McpClientError(
            "protocol_error",
            f"SSE stream ended without a JSON-RPC response matching id={request_id}",
        )

    async def _send_jsonrpc(
        self,
        *,
        target: ResolvedTarget,
        auth_headers: dict[str, str],
        payload: dict[str, Any],
        timeout_s: float,
        session_id: str | None,
        protocol_version: str | None,
        expect_response: bool,
        session_secrets: list[str],
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Send one Streamable HTTP JSON-RPC 2.0 POST over pinned IP with strict bounds."""
        pinned_url = _build_pinned_url(target)
        headers: dict[str, str] = {
            "Host": target.host_header,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": f"faren/{__version__}",
        }
        headers.update(auth_headers)
        if protocol_version is not None:
            headers["MCP-Protocol-Version"] = protocol_version
        if session_id is not None:
            headers["Mcp-Session-Id"] = session_id

        extensions: dict[str, object] = (
            {"sni_hostname": target.host} if target.scheme == "https" else {}
        )
        body_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        try:
            async with self._create_client(timeout_s) as client:
                async with client.stream(
                    "POST",
                    pinned_url,
                    content=body_bytes,
                    headers=headers,
                    extensions=extensions,
                ) as response:
                    status_code = response.status_code
                    if status_code in _REDIRECT_STATUS_CODES or 300 <= status_code < 400:
                        raise McpClientError(
                            "redirect_blocked",
                            f"MCP server responded with HTTP {status_code} redirect "
                            "(redirects are blocked fail-closed)",
                        )

                    raw_session_header = response.headers.get("mcp-session-id")
                    next_session_id = session_id
                    if raw_session_header is not None:
                        session_secrets.append(raw_session_header)
                        try:
                            next_session_id = validate_mcp_session_id(raw_session_header)
                        except ValueError as exc:
                            raise McpClientError("protocol_error", str(exc)) from exc
                        session_secrets.append(next_session_id)

                    if not expect_response:
                        if status_code not in _ACCEPTED_NOTIFICATION_STATUSES:
                            raise McpClientError(
                                "http_error",
                                f"MCP server rejected notification with HTTP {status_code}",
                            )
                        return None, next_session_id

                    if status_code < 200 or status_code >= 300:
                        raise McpClientError(
                            "http_error",
                            f"MCP server returned HTTP {status_code}",
                        )

                    req_id = payload.get("id")
                    if not isinstance(req_id, int):
                        raise McpClientError(
                            "protocol_error", "Missing integer JSON-RPC request id"
                        )

                    media_type = _extract_media_type(response.headers.get("content-type"))
                    if media_type == "text/event-stream":
                        msg = await self._read_bounded_sse_response(response, request_id=req_id)
                        return msg, next_session_id
                    if media_type in ("application/json", "application/problem+json", ""):
                        msg = await self._read_bounded_json_response(response, request_id=req_id)
                        return msg, next_session_id
                    raise McpClientError(
                        "protocol_error",
                        f"Unsupported MCP response Content-Type {media_type!r}",
                    )
        except McpClientError:
            raise
        except httpx.TimeoutException as exc:
            scrubbed = redact_and_truncate_utf8(
                str(exc),
                max_bytes=MCP_TOOL_CALL_ERROR_MAX_BYTES,
                secrets=self._collect_secrets(session_secrets),
            )
            raise McpClientError("timeout", f"MCP request timed out: {scrubbed}") from exc
        except httpx.HTTPError as exc:
            scrubbed = redact_and_truncate_utf8(
                str(exc),
                max_bytes=MCP_TOOL_CALL_ERROR_MAX_BYTES,
                secrets=self._collect_secrets(session_secrets),
            )
            raise McpClientError(
                "transport_error", f"MCP HTTP transport error: {scrubbed}"
            ) from exc

    async def _handshake(
        self,
        *,
        target: ResolvedTarget,
        auth_headers: dict[str, str],
        timeout_s: float,
        session_secrets: list[str],
    ) -> tuple[str | None, str]:
        """Run ``initialize`` -> ``notifications/initialized`` -> ``(session_id, version)``."""
        init_payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "faren", "version": __version__},
            },
        }
        init_msg, session_id = await self._send_jsonrpc(
            target=target,
            auth_headers=auth_headers,
            payload=init_payload,
            timeout_s=timeout_s,
            session_id=None,
            protocol_version=None,
            expect_response=True,
            session_secrets=session_secrets,
        )
        if init_msg is None:
            raise McpClientError("protocol_error", "Empty response to MCP initialize")
        if "error" in init_msg and init_msg["error"] is not None:
            err_msg = redact_and_truncate_utf8(
                json.dumps(init_msg["error"], ensure_ascii=False),
                max_bytes=MCP_TOOL_CALL_ERROR_MAX_BYTES,
                secrets=self._collect_secrets(session_secrets),
            )
            raise McpClientError("protocol_error", f"MCP initialize error: {err_msg}")
        result = init_msg.get("result")
        if not isinstance(result, dict):
            raise McpClientError("protocol_error", "MCP initialize result must be a JSON object")

        negotiated_version = MCP_PROTOCOL_VERSION
        raw_version = result.get("protocolVersion")
        if isinstance(raw_version, str) and raw_version.strip():
            candidate = raw_version.strip()
            if len(candidate) <= 64 and all(0x21 <= ord(ch) <= 0x7E for ch in candidate):
                negotiated_version = candidate

        initialized_payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
        }
        _ignored, session_id = await self._send_jsonrpc(
            target=target,
            auth_headers=auth_headers,
            payload=initialized_payload,
            timeout_s=timeout_s,
            session_id=session_id,
            protocol_version=negotiated_version,
            expect_response=False,
            session_secrets=session_secrets,
        )
        return session_id, negotiated_version

    async def discover_tools(self, server: McpServerRow) -> list[McpDiscoveredTool]:
        """Connect over pinned-IP Streamable HTTP and return bounded sanitized discovered tools."""
        session_secrets: list[str] = []
        try:
            async with asyncio.timeout(server.timeout_s):
                target = await self._resolve_and_verify_target(server.endpoint_url)
                auth_headers, auth_secrets = await self._resolve_auth_header(
                    target,
                    auth_secret_name=server.auth_secret_name,
                    auth_header_name=server.auth_header_name,
                    auth_prefix=server.auth_prefix,
                )
                session_secrets.extend(auth_secrets)
                session_id, protocol_version = await self._handshake(
                    target=target,
                    auth_headers=auth_headers,
                    timeout_s=server.timeout_s,
                    session_secrets=session_secrets,
                )

                discovered: list[McpDiscoveredTool] = []
                seen_names: set[str] = set()
                cursor: str | None = None
                req_id = 2

                for _page in range(MCP_MAX_LIST_PAGES):
                    params: dict[str, Any] = {}
                    if cursor is not None:
                        params["cursor"] = cursor
                    list_payload: dict[str, Any] = {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": "tools/list",
                        "params": params,
                    }
                    req_id += 1
                    msg, session_id = await self._send_jsonrpc(
                        target=target,
                        auth_headers=auth_headers,
                        payload=list_payload,
                        timeout_s=server.timeout_s,
                        session_id=session_id,
                        protocol_version=protocol_version,
                        expect_response=True,
                        session_secrets=session_secrets,
                    )
                    if msg is None:
                        raise McpClientError("protocol_error", "Empty response to tools/list")
                    if "error" in msg and msg["error"] is not None:
                        err_msg = redact_and_truncate_utf8(
                            json.dumps(msg["error"], ensure_ascii=False),
                            max_bytes=MCP_TOOL_CALL_ERROR_MAX_BYTES,
                            secrets=self._collect_secrets(session_secrets),
                        )
                        raise McpClientError("protocol_error", f"MCP tools/list error: {err_msg}")
                    result = msg.get("result")
                    if not isinstance(result, dict):
                        raise McpClientError(
                            "protocol_error", "MCP tools/list result must be a JSON object"
                        )
                    raw_tools = result.get("tools")
                    if not isinstance(raw_tools, list):
                        raise McpClientError(
                            "protocol_error", "MCP tools/list result.tools must be a list"
                        )

                    all_secrets = self._collect_secrets(session_secrets)
                    for raw_tool in raw_tools:
                        if len(discovered) >= MCP_MAX_DISCOVERED_TOOLS:
                            break
                        if not isinstance(raw_tool, dict):
                            raise McpClientError(
                                "protocol_error", "MCP tools/list entry must be a JSON object"
                            )
                        raw_name = raw_tool.get("name")
                        if not isinstance(raw_name, str):
                            raise McpClientError(
                                "protocol_error", "MCP tool entry missing string 'name'"
                            )
                        try:
                            clean_name = validate_mcp_tool_name(raw_name)
                        except ValueError as exc:
                            raise McpClientError("protocol_error", str(exc)) from exc
                        if clean_name in seen_names:
                            continue
                        seen_names.add(clean_name)

                        raw_desc = raw_tool.get("description")
                        clean_desc = (
                            redact_and_truncate_chars(
                                raw_desc,
                                max_chars=MCP_TOOL_DESCRIPTION_MAX_CHARS,
                                secrets=all_secrets,
                            )
                            if isinstance(raw_desc, str)
                            else ""
                        )

                        raw_schema = raw_tool.get("inputSchema")
                        if raw_schema is None:
                            clean_schema: dict[str, Any] = {"type": "object"}
                        elif isinstance(raw_schema, dict):
                            scrubbed_schema_str = redact_and_truncate_utf8(
                                json.dumps(raw_schema, ensure_ascii=False, separators=(",", ":")),
                                max_bytes=MCP_TOOL_SCHEMA_MAX_BYTES + 1,
                                secrets=all_secrets,
                            )
                            if len(scrubbed_schema_str.encode("utf-8")) > MCP_TOOL_SCHEMA_MAX_BYTES:
                                raise McpClientError(
                                    "protocol_error",
                                    f"Tool {clean_name!r} inputSchema exceeds "
                                    f"{MCP_TOOL_SCHEMA_MAX_BYTES} UTF-8 bytes",
                                )
                            try:
                                parsed_schema = json.loads(scrubbed_schema_str)
                            except ValueError as exc:
                                raise McpClientError(
                                    "protocol_error",
                                    f"Tool {clean_name!r} inputSchema is invalid JSON after "
                                    "sanitization",
                                ) from exc
                            if not isinstance(parsed_schema, dict):
                                raise McpClientError(
                                    "protocol_error",
                                    f"Tool {clean_name!r} inputSchema must be a JSON object",
                                )
                            clean_schema = cast(dict[str, Any], parsed_schema)
                        else:
                            raise McpClientError(
                                "protocol_error",
                                f"Tool {clean_name!r} inputSchema must be a JSON object",
                            )

                        read_only_hint: bool | None = None
                        annotations = raw_tool.get("annotations")
                        if isinstance(annotations, dict) and isinstance(
                            annotations.get("readOnlyHint"), bool
                        ):
                            read_only_hint = annotations["readOnlyHint"]

                        discovered.append(
                            McpDiscoveredTool(
                                name=clean_name,
                                description=clean_desc,
                                input_schema=clean_schema,
                                read_only_hint=read_only_hint,
                            )
                        )

                    if len(discovered) >= MCP_MAX_DISCOVERED_TOOLS:
                        break
                    next_cursor = result.get("nextCursor")
                    if isinstance(next_cursor, str) and next_cursor:
                        cursor = next_cursor
                    else:
                        break

                serialized_tools = json.dumps(
                    [tool.model_dump() for tool in discovered],
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                if len(serialized_tools.encode("utf-8")) > MCP_DISCOVERED_TOOLS_MAX_BYTES:
                    raise McpClientError(
                        "protocol_error",
                        f"Discovered tool catalog exceeds {MCP_DISCOVERED_TOOLS_MAX_BYTES} bytes",
                    )
                return discovered
        except McpClientError as exc:
            scrubbed_msg = redact_and_truncate_utf8(
                exc.message,
                max_bytes=MCP_TOOL_CALL_ERROR_MAX_BYTES,
                secrets=self._collect_secrets(session_secrets),
            )
            raise McpClientError(exc.code, scrubbed_msg) from exc
        except TimeoutError as exc:
            raise McpClientError(
                "timeout",
                f"MCP tool discovery timed out after {server.timeout_s:.1f}s",
            ) from exc

    async def call_tool(
        self,
        server: McpServerRow,
        *,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> McpToolExecutionOutput:
        """Execute a single MCP ``tools/call`` under one total deadline and scrub outputs."""
        started = time.monotonic()
        session_secrets: list[str] = []

        def _elapsed_ms() -> int:
            return max(0, int((time.monotonic() - started) * 1000))

        try:
            async with asyncio.timeout(server.timeout_s):
                target = await self._resolve_and_verify_target(server.endpoint_url)
                auth_headers, auth_secrets = await self._resolve_auth_header(
                    target,
                    auth_secret_name=server.auth_secret_name,
                    auth_header_name=server.auth_header_name,
                    auth_prefix=server.auth_prefix,
                )
                session_secrets.extend(auth_secrets)
                session_id, protocol_version = await self._handshake(
                    target=target,
                    auth_headers=auth_headers,
                    timeout_s=server.timeout_s,
                    session_secrets=session_secrets,
                )

                call_payload: dict[str, Any] = {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": tool_name,
                        "arguments": arguments,
                    },
                }
                msg, _session_id = await self._send_jsonrpc(
                    target=target,
                    auth_headers=auth_headers,
                    payload=call_payload,
                    timeout_s=server.timeout_s,
                    session_id=session_id,
                    protocol_version=protocol_version,
                    expect_response=True,
                    session_secrets=session_secrets,
                )
                all_secrets = self._collect_secrets(session_secrets)
                if msg is None:
                    return McpToolExecutionOutput(
                        status="error",
                        result_preview=None,
                        error_message="Empty response from MCP tools/call",
                        duration_ms=_elapsed_ms(),
                    )
                if "error" in msg and msg["error"] is not None:
                    err_text = redact_and_truncate_utf8(
                        json.dumps(msg["error"], ensure_ascii=False),
                        max_bytes=MCP_TOOL_CALL_ERROR_MAX_BYTES,
                        secrets=all_secrets,
                    )
                    return McpToolExecutionOutput(
                        status="error",
                        result_preview=None,
                        error_message=err_text,
                        duration_ms=_elapsed_ms(),
                    )

                result_obj = msg.get("result")
                if not isinstance(result_obj, dict):
                    return McpToolExecutionOutput(
                        status="error",
                        result_preview=None,
                        error_message="MCP tools/call result must be a JSON object",
                        duration_ms=_elapsed_ms(),
                    )

                is_error, raw_preview = _format_tool_call_result(result_obj)
                if is_error:
                    return McpToolExecutionOutput(
                        status="error",
                        result_preview=redact_and_truncate_utf8(
                            raw_preview,
                            max_bytes=MCP_TOOL_CALL_RESULT_MAX_BYTES,
                            secrets=all_secrets,
                        ),
                        error_message=redact_and_truncate_utf8(
                            raw_preview or "Tool returned isError=true",
                            max_bytes=MCP_TOOL_CALL_ERROR_MAX_BYTES,
                            secrets=all_secrets,
                        ),
                        duration_ms=_elapsed_ms(),
                    )

                return McpToolExecutionOutput(
                    status="ok",
                    result_preview=redact_and_truncate_utf8(
                        raw_preview,
                        max_bytes=MCP_TOOL_CALL_RESULT_MAX_BYTES,
                        secrets=all_secrets,
                    ),
                    error_message=None,
                    duration_ms=_elapsed_ms(),
                )
        except TimeoutError:
            return McpToolExecutionOutput(
                status="timeout",
                result_preview=None,
                error_message=f"MCP tool call timed out after {server.timeout_s:.1f}s",
                duration_ms=_elapsed_ms(),
            )
        except McpClientError as exc:
            all_secrets = self._collect_secrets(session_secrets)
            status: Literal["error", "timeout"] = "timeout" if exc.code == "timeout" else "error"
            return McpToolExecutionOutput(
                status=status,
                result_preview=None,
                error_message=redact_and_truncate_utf8(
                    exc.message,
                    max_bytes=MCP_TOOL_CALL_ERROR_MAX_BYTES,
                    secrets=all_secrets,
                ),
                duration_ms=_elapsed_ms(),
            )


__all__ = [
    "McpClientError",
    "McpClientErrorCode",
    "McpClientManager",
]
