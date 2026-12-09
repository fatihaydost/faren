"""Pure ASGI localhost security guard for Host, Origin, and Sec-Fetch-Site headers."""

from __future__ import annotations

import json
from collections.abc import Iterable
from urllib.parse import urlsplit

from starlette.types import ASGIApp, Receive, Scope, Send

ALLOWED_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
ALLOWED_SEC_FETCH_SITES: frozenset[str] = frozenset({"same-origin", "same-site", "none"})
DEFAULT_ALLOWED_ORIGIN_PORTS: frozenset[int] = frozenset({8000, 5173})

_HOST_FORBIDDEN_CHARS: frozenset[str] = frozenset({"@", "/", "\\", "?", "#", "%"})
_ORIGIN_FORBIDDEN_CHARS: frozenset[str] = frozenset({"@", "\\", "?", "#", "%"})


def _has_whitespace_or_control(value: str) -> bool:
    return not value.isascii() or any(
        ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value
    )


def validate_port_allowlist(ports: Iterable[int]) -> frozenset[int]:
    """Validate and freeze an allowlist of TCP port numbers (1..65535)."""
    validated: set[int] = set()
    for port in ports:
        if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
            raise ValueError(f"Invalid allowed origin port {port!r}; expected int in 1..65535")
        validated.add(port)
    return frozenset(validated)


def _extract_ascii_headers(
    raw_headers: Iterable[tuple[bytes, bytes]],
    target_name: bytes,
) -> list[str] | None:
    """Extract ASCII header values matching target_name; return None on non-ASCII/control bytes."""
    values: list[str] = []
    for raw_name, raw_value in raw_headers:
        if raw_name.lower() == target_name:
            try:
                decoded = raw_value.decode("ascii")
            except UnicodeDecodeError:
                return None
            if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in decoded):
                return None
            values.append(decoded)
    return values


def is_valid_localhost_host(host: str) -> bool:
    """Return True iff Host is an exact loopback authority with an optional valid port."""
    if not host or _has_whitespace_or_control(host):
        return False
    if any(ch in _HOST_FORBIDDEN_CHARS for ch in host):
        return False

    try:
        parsed = urlsplit(f"http://{host}")
        port = parsed.port
    except ValueError:
        return False

    if parsed.scheme != "http":
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.path != "" or parsed.query != "" or parsed.fragment != "":
        return False

    hostname = parsed.hostname
    if hostname not in ALLOWED_LOOPBACK_HOSTS:
        return False

    expected_host = "[::1]" if hostname == "::1" else hostname
    if port is None:
        return host.lower() == expected_host
    if not (1 <= port <= 65535):
        return False
    return host.lower() == f"{expected_host}:{port}"


def is_valid_localhost_origin(
    origin: str,
    allowed_ports: frozenset[int] = DEFAULT_ALLOWED_ORIGIN_PORTS,
) -> bool:
    """Return True iff Origin is an http loopback origin on an explicit allowlisted port."""
    if not origin or _has_whitespace_or_control(origin):
        return False
    if any(ch in _ORIGIN_FORBIDDEN_CHARS for ch in origin):
        return False

    try:
        parsed = urlsplit(origin)
        port = parsed.port
    except ValueError:
        return False

    if parsed.scheme != "http":
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.path != "" or parsed.query != "" or parsed.fragment != "":
        return False

    hostname = parsed.hostname
    if hostname not in ALLOWED_LOOPBACK_HOSTS:
        return False
    if port is None or port not in allowed_ports:
        return False

    expected_host = "[::1]" if hostname == "::1" else hostname
    return origin.lower() == f"http://{expected_host}:{port}"


def is_allowed_sec_fetch_site(value: str) -> bool:
    """Return True iff every Sec-Fetch-Site token is in {same-origin, same-site, none}."""
    if not value.isascii():
        return False
    tokens = [part.strip().lower() for part in value.split(",")]
    if not tokens or any(not token for token in tokens):
        return False
    return all(token in ALLOWED_SEC_FETCH_SITES for token in tokens)


async def _send_forbidden_http(send: Send, detail: str, *, is_head: bool) -> None:
    body = json.dumps({"detail": detail}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 403,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
            ],
        }
    )
    await send(
        {
            "type": "http.response.body",
            "body": b"" if is_head else body,
            "more_body": False,
        }
    )


class LocalhostGuardMiddleware:
    """Pure ASGI middleware enforcing loopback Host, Origin port allowlist, and Sec-Fetch-Site.

    Never emits ``Access-Control-Allow-*`` headers and passes valid requests straight through
    without wrapping or buffering ``receive``/``send`` so SSE streams flush immediately.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        allowed_origin_ports: Iterable[int] = DEFAULT_ALLOWED_ORIGIN_PORTS,
    ) -> None:
        self._app = app
        self._allowed_origin_ports = validate_port_allowlist(allowed_origin_ports)

    @property
    def allowed_origin_ports(self) -> frozenset[int]:
        """Allowlisted TCP ports accepted in browser Origin headers."""
        return self._allowed_origin_ports

    def _validate_request_headers(
        self,
        raw_headers: Iterable[tuple[bytes, bytes]],
    ) -> str | None:
        host_values = _extract_ascii_headers(raw_headers, b"host")
        if host_values is None or len(host_values) != 1:
            return "Forbidden Host header"
        if not is_valid_localhost_host(host_values[0]):
            return "Forbidden Host header"

        origin_values = _extract_ascii_headers(raw_headers, b"origin")
        if origin_values is None or len(origin_values) > 1:
            return "Forbidden Origin header"
        if len(origin_values) == 1 and not is_valid_localhost_origin(
            origin_values[0],
            self._allowed_origin_ports,
        ):
            return "Forbidden Origin header"

        sec_fetch_values = _extract_ascii_headers(raw_headers, b"sec-fetch-site")
        if sec_fetch_values is None:
            return "Forbidden Sec-Fetch-Site header"
        for value in sec_fetch_values:
            if not is_allowed_sec_fetch_site(value):
                return "Forbidden Sec-Fetch-Site header"

        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope_type = scope.get("type")
        if scope_type not in ("http", "websocket"):
            await self._app(scope, receive, send)
            return

        raw_headers: Iterable[tuple[bytes, bytes]] = scope.get("headers", ())
        rejection = self._validate_request_headers(raw_headers)
        if rejection is not None:
            if scope_type == "http":
                method = str(scope.get("method", "")).upper()
                await _send_forbidden_http(send, rejection, is_head=method == "HEAD")
            else:
                await send({"type": "websocket.close", "code": 1008, "reason": rejection})
            return

        await self._app(scope, receive, send)


__all__ = [
    "ALLOWED_LOOPBACK_HOSTS",
    "ALLOWED_SEC_FETCH_SITES",
    "DEFAULT_ALLOWED_ORIGIN_PORTS",
    "LocalhostGuardMiddleware",
    "is_allowed_sec_fetch_site",
    "is_valid_localhost_host",
    "is_valid_localhost_origin",
    "validate_port_allowlist",
]
