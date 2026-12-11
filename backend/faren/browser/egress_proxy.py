"""Host-side SSRF egress proxy for the ``faren-browser`` container (ADR-001 Amendment 2, C6).

The browser container runs with ``--network=none``; its only route to the outside world is a
Unix domain socket bind-mounted from the host. ``HostSSRFEgressProxy`` listens on that socket and
speaks a deliberately small, strict subset of HTTP/1.1 proxying:

* plain ``http://`` absolute-URI requests (forwarded with ``Connection: close``), and
* ``CONNECT host:port`` tunnels (relayed as opaque bytes, so TLS stays end-to-end).

Every request is validated with :func:`validate_and_resolve_url` and dialed to the pinned IP it
returned (no second DNS lookup), under a browser-specific port allowlist and mandatory per-fetch
request/byte budgets.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import os
import re
import stat
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from ipaddress import IPv6Address
from pathlib import Path
from types import TracebackType
from typing import Final, Literal, Self
from urllib.parse import urlsplit, urlunsplit

from faren.fetch.ssrf import (
    DNSResolver,
    FetchPolicy,
    ResolvedTarget,
    SSRFBlockedError,
    validate_and_resolve_url,
)

DEFAULT_MAX_REQUESTS_PER_FETCH: Final[int] = 200
DEFAULT_MAX_TOTAL_BYTES_PER_FETCH: Final[int] = 30 * 1024 * 1024
DEFAULT_MAX_TUNNEL_BYTES: Final[int] = 25 * 1024 * 1024
DEFAULT_MAX_CONNECTIONS: Final[int] = 64
MAX_HEADER_BLOCK_BYTES: Final[int] = 64 * 1024

_HTTP_PORT: Final[int] = 80
_HTTPS_PORT: Final[int] = 443
_RELAY_CHUNK_BYTES: Final[int] = 64 * 1024
_SOCKET_MODE: Final[int] = 0o666
_ERROR_WRITE_TIMEOUT_S: Final[float] = 1.0
_CLOSE_TIMEOUT_S: Final[float] = 1.0
_LINGER_TIMEOUT_S: Final[float] = 0.5
_LINGER_MAX_BYTES: Final[int] = 256 * 1024
_SERVER_CLOSE_TIMEOUT_S: Final[float] = 5.0

_FORWARDABLE_METHODS: Final[frozenset[str]] = frozenset(
    {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
)
_SUPPORTED_VERSIONS: Final[frozenset[str]] = frozenset({"HTTP/1.1", "HTTP/1.0"})
_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_HOP_BY_HOP_HEADERS: Final[frozenset[str]] = frozenset(
    {
        "connection",
        "keep-alive",
        "upgrade",
        "te",
        "trailer",
        "transfer-encoding",
        "host",
        "content-length",
    }
)
_REASONS: Final[dict[int, str]] = {
    400: "Bad Request",
    403: "Forbidden",
    405: "Method Not Allowed",
    408: "Request Timeout",
    413: "Content Too Large",
    429: "Too Many Requests",
    431: "Request Header Fields Too Large",
    502: "Bad Gateway",
    503: "Service Unavailable",
    504: "Gateway Timeout",
}

UpstreamConnector = Callable[
    [str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]
]
"""Dials a pinned ``(ip, port)``; injectable so tests never reach the real network."""


async def _open_tcp_connection(
    host: str, port: int
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.open_connection(host, port)


@dataclass
class FetchBudget:
    """Mandatory per-fetch request and byte budget shared by every proxied connection.

    Once a byte charge is refused the budget is exhausted for the rest of the fetch, so later
    requests are rejected without dialing upstream.
    """

    max_requests: int = DEFAULT_MAX_REQUESTS_PER_FETCH
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES_PER_FETCH
    requests_used: int = 0
    bytes_used: int = 0
    exhausted: bool = False

    def __post_init__(self) -> None:
        for label, value in (
            ("max_requests", self.max_requests),
            ("max_total_bytes", self.max_total_bytes),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{label} must be a positive integer, got {value!r}")

    @property
    def remaining_bytes(self) -> int:
        return max(0, self.max_total_bytes - self.bytes_used)

    def try_consume_request(self) -> bool:
        if self.exhausted or self.requests_used >= self.max_requests:
            return False
        self.requests_used += 1
        return True

    def try_consume_bytes(self, count: int) -> bool:
        if self.exhausted or self.bytes_used + count > self.max_total_bytes:
            self.exhausted = True
            return False
        self.bytes_used += count
        return True


@dataclass(frozen=True)
class ProxyStats:
    """Lifetime counters for observability (snapshot; not reset with the fetch budget)."""

    allowed_requests: int = 0
    blocked_requests: int = 0
    budget_rejected_requests: int = 0
    rejected_connections: int = 0
    total_bytes_transferred: int = 0


class _Reject(Exception):
    """Request refused with an HTTP status before any upstream bytes were relayed."""

    def __init__(
        self,
        status: int,
        message: str,
        *,
        kind: Literal["blocked", "budget", "upstream"] = "blocked",
    ) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.kind = kind


class _RelayAbort(Exception):
    """A byte cap or budget was hit mid-stream; the connection is closed without a response."""


@dataclass(frozen=True)
class _ParsedRequest:
    method: str
    target: str
    headers: tuple[tuple[str, str], ...]


def _is_visible_ascii(value: str) -> bool:
    return all(0x21 <= ord(ch) <= 0x7E for ch in value)


def _parse_head(head: bytes) -> _ParsedRequest:
    text = head[: -len(b"\r\n\r\n")].decode("latin-1")
    lines = text.split("\r\n")
    request_line = lines[0]
    if "\r" in text.replace("\r\n", "") or "\n" in text.replace("\r\n", ""):
        raise _Reject(400, "bare CR or LF in request head")

    parts = request_line.split(" ")
    if len(parts) != 3 or not all(parts):
        raise _Reject(400, "malformed request line")
    method, target, version = parts
    if not _TOKEN_RE.match(method):
        raise _Reject(400, "malformed request method")
    if not _is_visible_ascii(target):
        raise _Reject(400, "request target contains control or non-ASCII characters")
    if version not in _SUPPORTED_VERSIONS:
        raise _Reject(400, f"unsupported HTTP version {version!r}")
    if method != "CONNECT" and method not in _FORWARDABLE_METHODS:
        raise _Reject(405, f"method {method} not allowed")

    headers: list[tuple[str, str]] = []
    for line in lines[1:]:
        if not line:
            raise _Reject(400, "empty header line")
        if line[0] in " \t":
            raise _Reject(400, "obsolete header line folding is not allowed")
        name, sep, raw_value = line.partition(":")
        if not sep or not _TOKEN_RE.match(name):
            raise _Reject(400, "malformed header field")
        value = raw_value.strip(" \t")
        if any((ord(ch) < 0x20 and ch != "\t") or ord(ch) == 0x7F for ch in value):
            raise _Reject(400, f"control character in header {name!r}")
        headers.append((name, value))
    return _ParsedRequest(method=method, target=target, headers=tuple(headers))


def _header_values(request: _ParsedRequest, name: str) -> list[str]:
    lowered = name.lower()
    return [value for key, value in request.headers if key.lower() == lowered]


def _parse_body_length(request: _ParsedRequest) -> int | None:
    transfer_encodings = _header_values(request, "Transfer-Encoding")
    content_lengths = _header_values(request, "Content-Length")
    if transfer_encodings and content_lengths:
        raise _Reject(400, "conflicting Transfer-Encoding and Content-Length")
    if transfer_encodings:
        raise _Reject(400, "Transfer-Encoding request bodies are not supported")
    if not content_lengths:
        return None
    if len(content_lengths) != 1:
        raise _Reject(400, "multiple Content-Length headers")
    raw = content_lengths[0]
    if not raw.isascii() or not raw.isdigit() or len(raw) > 18:
        raise _Reject(400, "invalid Content-Length")
    return int(raw)


def _parse_port(raw: str) -> int:
    if not raw.isascii() or not raw.isdigit() or (len(raw) > 1 and raw.startswith("0")):
        raise _Reject(400, "invalid CONNECT port")
    port = int(raw)
    if not 1 <= port <= 65535:
        raise _Reject(400, "CONNECT port out of range")
    return port


def _connect_target_url(target: str) -> tuple[str, int]:
    """Validate a ``CONNECT`` authority-form target and return ``(https_url, port)``."""
    if "@" in target:
        raise _Reject(400, "userinfo is not allowed in CONNECT authority")
    if any(ch in target for ch in "/?#\\%"):
        raise _Reject(400, "malformed CONNECT authority")
    if target.startswith("["):
        end = target.find("]:")
        if end == -1:
            raise _Reject(400, "malformed bracketed IPv6 CONNECT authority")
        host = target[1:end]
        try:
            IPv6Address(host)
        except ValueError as exc:
            raise _Reject(400, "invalid IPv6 literal in CONNECT authority") from exc
        port = _parse_port(target[end + 2 :])
        return f"https://[{host}]:{port}/", port
    if target.count(":") != 1:
        raise _Reject(400, "CONNECT authority must be host:port (bracket IPv6 literals)")
    host, raw_port = target.split(":")
    if not host or "[" in host or "]" in host:
        raise _Reject(400, "malformed CONNECT host")
    port = _parse_port(raw_port)
    return f"https://{host}:{port}/", port


def _http_target(target: str) -> tuple[str, str]:
    """Validate an absolute ``http://`` request target; return ``(url, origin_form_path)``."""
    lowered = target.lower()
    if lowered.startswith("https://"):
        raise _Reject(400, "https:// targets must use CONNECT")
    if not lowered.startswith("http://"):
        raise _Reject(400, "proxy requests require an absolute http:// URI")
    try:
        parsed = urlsplit(target)
        _ = parsed.port
    except ValueError as exc:
        raise _Reject(400, "malformed request URI") from exc
    if "@" in parsed.netloc:
        raise _Reject(400, "userinfo is not allowed in request URI")
    if not parsed.netloc:
        raise _Reject(400, "request URI is missing a host")
    path = parsed.path or "/"
    if not path.startswith("/"):
        raise _Reject(400, "malformed request path")
    origin_form = f"{path}?{parsed.query}" if parsed.query else path
    url = urlunsplit(("http", parsed.netloc, path, parsed.query, ""))
    return url, origin_form


def _forwarded_headers(request: _ParsedRequest) -> list[tuple[str, str]]:
    """Drop hop-by-hop and ``Proxy-*`` headers, plus any header named by ``Connection``."""
    connection_tokens = {
        token.strip().lower()
        for value in _header_values(request, "Connection")
        for token in value.split(",")
        if token.strip()
    }
    kept: list[tuple[str, str]] = []
    for name, value in request.headers:
        lowered = name.lower()
        if (
            lowered in _HOP_BY_HOP_HEADERS
            or lowered.startswith("proxy-")
            or lowered in connection_tokens
        ):
            continue
        kept.append((name, value))
    return kept


def _error_response(status: int, message: str) -> bytes:
    body = f"{message}\n".encode()
    head = (
        f"HTTP/1.1 {status} {_REASONS.get(status, 'Error')}\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n"
    )
    return head.encode("ascii") + body


async def _close_writer(writer: asyncio.StreamWriter) -> None:
    writer.close()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(writer.wait_closed(), _CLOSE_TIMEOUT_S)


class HostSSRFEgressProxy:
    """Strict HTTP/1.1 + ``CONNECT`` egress proxy on a host Unix socket (ADR-001 §9, C6).

    The caller owns the ``0700`` parent directory of ``sock_path``; the socket itself is
    ``0666`` so the container's UID ``10001`` can connect through the single-file bind mount.
    """

    def __init__(
        self,
        sock_path: Path,
        *,
        policy: FetchPolicy,
        resolver: DNSResolver,
        max_connections: int = DEFAULT_MAX_CONNECTIONS,
        max_tunnel_bytes: int = DEFAULT_MAX_TUNNEL_BYTES,
        max_request_body_bytes: int | None = None,
        tunnel_idle_timeout_s: float = 30.0,
        tunnel_max_duration_s: float = 60.0,
        connector: UpstreamConnector | None = None,
    ) -> None:
        for label, int_value in (
            ("max_connections", max_connections),
            ("max_tunnel_bytes", max_tunnel_bytes),
        ):
            if isinstance(int_value, bool) or int_value <= 0:
                raise ValueError(f"{label} must be a positive integer, got {int_value!r}")
        for label, float_value in (
            ("tunnel_idle_timeout_s", tunnel_idle_timeout_s),
            ("tunnel_max_duration_s", tunnel_max_duration_s),
        ):
            if not float_value > 0:
                raise ValueError(f"{label} must be positive, got {float_value!r}")

        self._sock_path = Path(sock_path)
        self._policy = policy
        self._resolver = resolver
        self._max_connections = max_connections
        self._max_tunnel_bytes = max_tunnel_bytes
        self._max_request_body_bytes = (
            policy.max_response_bytes if max_request_body_bytes is None else max_request_body_bytes
        )
        self._tunnel_idle_timeout_s = tunnel_idle_timeout_s
        self._tunnel_max_duration_s = tunnel_max_duration_s
        self._connector: UpstreamConnector = connector or _open_tcp_connection

        self._budget = FetchBudget()
        self._stats = ProxyStats()
        self._server: asyncio.Server | None = None
        self._active: set[asyncio.Task[None]] = set()
        self._closed = False

    # ------------------------------------------------------------------ public API

    @property
    def sock_path(self) -> Path:
        return self._sock_path

    @property
    def stats(self) -> ProxyStats:
        return self._stats

    @property
    def fetch_budget(self) -> FetchBudget:
        return self._budget

    @property
    def active_connections(self) -> int:
        return len(self._active)

    def reset_fetch_budget(
        self,
        max_requests: int = DEFAULT_MAX_REQUESTS_PER_FETCH,
        max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES_PER_FETCH,
    ) -> FetchBudget:
        """Install a fresh mandatory budget for the next browser fetch and return it."""
        self._budget = FetchBudget(max_requests=max_requests, max_total_bytes=max_total_bytes)
        return self._budget

    begin_fetch_budget = reset_fetch_budget

    async def start(self) -> None:
        if self._server is not None or self._closed:
            raise RuntimeError("HostSSRFEgressProxy can only be started once")
        self._server = await asyncio.start_unix_server(
            self._handle_client, path=str(self._sock_path), limit=MAX_HEADER_BLOCK_BYTES
        )
        os.chmod(self._sock_path, _SOCKET_MODE)

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        server, self._server = self._server, None
        if server is not None:
            server.close()
        tasks = list(self._active)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if server is not None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(server.wait_closed(), _SERVER_CLOSE_TIMEOUT_S)
        with contextlib.suppress(FileNotFoundError):
            if stat.S_ISSOCK(os.lstat(self._sock_path).st_mode):
                os.unlink(self._sock_path)

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    # ------------------------------------------------------------------ accounting

    def _bump(self, **deltas: int) -> None:
        self._stats = dataclasses.replace(
            self._stats,
            **{name: getattr(self._stats, name) + delta for name, delta in deltas.items()},
        )

    def _charge_bytes(self, count: int, *, local_cap_exceeded: bool = False) -> bool:
        """Charge ``count`` relayed bytes to the fetch budget; False means abort the stream.

        A per-response or per-tunnel cap overflow still exhausts the fetch budget when the same
        chunk would also have overflowed it, so which cap trips first never matters.
        """
        if local_cap_exceeded:
            if count > self._budget.remaining_bytes:
                self._budget.exhausted = True
            return False
        if not self._budget.try_consume_bytes(count):
            return False
        self._bump(total_bytes_transferred=count)
        return True

    def _consume_request(self) -> None:
        if not self._budget.try_consume_request():
            raise _Reject(429, "per-fetch proxy budget exhausted", kind="budget")

    # ------------------------------------------------------------------ connection handling

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if self._closed or task is None or len(self._active) >= self._max_connections:
            self._bump(rejected_connections=1)
            await self._send_error(writer, 503, "proxy connection limit reached")
            await self._linger(reader, writer)
            await _close_writer(writer)
            return

        self._active.add(task)
        try:
            await self._serve(reader, writer)
        except _Reject as reject:
            if reject.kind == "budget":
                self._bump(budget_rejected_requests=1)
            elif reject.kind == "blocked":
                self._bump(blocked_requests=1)
            await self._send_error(writer, reject.status, reject.message)
            await self._linger(reader, writer)
        except (_RelayAbort, ConnectionError, TimeoutError, asyncio.IncompleteReadError):
            pass
        finally:
            self._active.discard(task)
            await _close_writer(writer)

    async def _send_error(self, writer: asyncio.StreamWriter, status: int, message: str) -> None:
        with contextlib.suppress(Exception):
            writer.write(_error_response(status, message))
            await asyncio.wait_for(writer.drain(), _ERROR_WRITE_TIMEOUT_S)

    async def _linger(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Half-close and briefly discard unread input so the error response is not lost.

        Closing an AF_UNIX socket with unread data makes the peer see ECONNRESET, which can
        swallow the response (e.g. ``431`` after an oversized header block). Bounded in both
        time and bytes so a hostile client cannot hold the slot open.
        """
        with contextlib.suppress(Exception):
            if writer.can_write_eof():
                writer.write_eof()
            async with asyncio.timeout(_LINGER_TIMEOUT_S):
                discarded = 0
                while discarded < _LINGER_MAX_BYTES:
                    chunk = await reader.read(_RELAY_CHUNK_BYTES)
                    if not chunk:
                        return
                    discarded += len(chunk)

    async def _read_head(self, reader: asyncio.StreamReader) -> bytes | None:
        try:
            async with asyncio.timeout(self._policy.read_timeout_s):
                return await reader.readuntil(b"\r\n\r\n")
        except asyncio.LimitOverrunError as exc:
            raise _Reject(431, "request header block exceeds 64 KiB") from exc
        except asyncio.IncompleteReadError:
            return None
        except TimeoutError as exc:
            raise _Reject(408, "timed out reading request head") from exc

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await self._read_head(reader)
        if head is None:
            return
        request = _parse_head(head)
        if request.method == "CONNECT":
            await self._serve_connect(request, reader, writer)
        else:
            await self._serve_http(request, reader, writer)

    async def _resolve(self, url: str) -> ResolvedTarget:
        try:
            async with asyncio.timeout(self._policy.connect_timeout_s):
                return await validate_and_resolve_url(
                    url, policy=self._policy, resolver=self._resolver
                )
        except SSRFBlockedError as exc:
            raise _Reject(403, f"blocked by SSRF policy: {exc.reason}") from exc
        except TimeoutError as exc:
            raise _Reject(504, "DNS resolution timed out", kind="upstream") from exc
        except OSError as exc:
            raise _Reject(502, "DNS resolution failed", kind="upstream") from exc

    def _check_port(self, target: ResolvedTarget, *, connect: bool) -> None:
        if (target.pinned_ip, target.port) in self._policy.dev_loopback_allow:
            return
        if connect and target.port != _HTTPS_PORT:
            raise _Reject(
                403,
                f"proxy port {target.port} not allowed (only port 443 permitted for CONNECT)",
            )
        if not connect and target.port != _HTTP_PORT:
            raise _Reject(
                403,
                f"proxy port {target.port} not allowed (only port 80 permitted for HTTP)",
            )

    async def _dial(
        self, target: ResolvedTarget
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        try:
            async with asyncio.timeout(self._policy.connect_timeout_s):
                return await self._connector(target.pinned_ip, target.port)
        except TimeoutError as exc:
            raise _Reject(504, "upstream connect timed out", kind="upstream") from exc
        except OSError as exc:
            raise _Reject(502, "upstream connect failed", kind="upstream") from exc

    # ------------------------------------------------------------------ CONNECT

    async def _serve_connect(
        self,
        request: _ParsedRequest,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        url, port = _connect_target_url(request.target)
        if _header_values(request, "Content-Length") or _header_values(
            request, "Transfer-Encoding"
        ):
            raise _Reject(400, "CONNECT must not carry a request body")
        self._consume_request()
        target = await self._resolve(url)
        if target.port != port:
            raise _Reject(400, "CONNECT port mismatch")
        self._check_port(target, connect=True)
        self._bump(allowed_requests=1)

        upstream_reader, upstream_writer = await self._dial(target)
        try:
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            await self._relay_tunnel(reader, writer, upstream_reader, upstream_writer)
        finally:
            await _close_writer(upstream_writer)

    async def _relay_tunnel(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        upstream_reader: asyncio.StreamReader,
        upstream_writer: asyncio.StreamWriter,
    ) -> None:
        loop = asyncio.get_running_loop()
        last_activity = loop.time()
        tunnel_bytes = 0

        async def pump(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            nonlocal last_activity, tunnel_bytes
            while True:
                data = await src.read(_RELAY_CHUNK_BYTES)
                if not data:
                    if dst.can_write_eof():
                        with contextlib.suppress(OSError, RuntimeError):
                            dst.write_eof()
                    return
                last_activity = loop.time()
                tunnel_bytes += len(data)
                if not self._charge_bytes(
                    len(data), local_cap_exceeded=tunnel_bytes > self._max_tunnel_bytes
                ):
                    raise _RelayAbort
                dst.write(data)
                await dst.drain()

        pumps = {
            asyncio.create_task(pump(client_reader, upstream_writer)),
            asyncio.create_task(pump(upstream_reader, client_writer)),
        }
        deadline = loop.time() + self._tunnel_max_duration_s
        try:
            pending = set(pumps)
            while pending:
                wait_s = min(deadline, last_activity + self._tunnel_idle_timeout_s) - loop.time()
                if wait_s <= 0:
                    return
                done, pending = await asyncio.wait(
                    pending, timeout=wait_s, return_when=asyncio.FIRST_COMPLETED
                )
                if any(not task.cancelled() and task.exception() is not None for task in done):
                    return
        finally:
            for task in pumps:
                task.cancel()
            await asyncio.gather(*pumps, return_exceptions=True)

    # ------------------------------------------------------------------ plain HTTP

    async def _serve_http(
        self,
        request: _ParsedRequest,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        url, origin_form = _http_target(request.target)
        body_length = _parse_body_length(request)
        if body_length is not None and body_length > self._max_request_body_bytes:
            raise _Reject(413, "request body exceeds proxy upload cap")
        self._consume_request()
        if body_length and body_length > self._budget.remaining_bytes:
            raise _Reject(
                429, "request body exceeds remaining per-fetch byte budget", kind="budget"
            )
        target = await self._resolve(url)
        self._check_port(target, connect=False)
        self._bump(allowed_requests=1)

        head_lines = [f"{request.method} {origin_form} HTTP/1.1", f"Host: {target.host_header}"]
        head_lines += [f"{name}: {value}" for name, value in _forwarded_headers(request)]
        if body_length is not None:
            head_lines.append(f"Content-Length: {body_length}")
        head_lines.append("Connection: close")
        upstream_head = ("\r\n".join(head_lines) + "\r\n\r\n").encode("latin-1")

        upstream_reader, upstream_writer = await self._dial(target)
        try:
            async with asyncio.timeout(self._policy.total_doc_timeout_s):
                upstream_writer.write(upstream_head)
                await self._forward_body(reader, upstream_writer, body_length or 0)
                await upstream_writer.drain()
                await self._relay_response(upstream_reader, writer)
        finally:
            await _close_writer(upstream_writer)

    async def _forward_body(
        self,
        reader: asyncio.StreamReader,
        upstream_writer: asyncio.StreamWriter,
        remaining: int,
    ) -> None:
        while remaining > 0:
            chunk = await asyncio.wait_for(
                reader.read(min(remaining, _RELAY_CHUNK_BYTES)), self._policy.read_timeout_s
            )
            if not chunk:
                raise _RelayAbort
            if not self._charge_bytes(len(chunk)):
                raise _RelayAbort
            remaining -= len(chunk)
            upstream_writer.write(chunk)
            await upstream_writer.drain()

    async def _relay_response(
        self, upstream_reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        response_bytes = 0
        while True:
            chunk = await asyncio.wait_for(
                upstream_reader.read(_RELAY_CHUNK_BYTES), self._policy.read_timeout_s
            )
            if not chunk:
                return
            response_bytes += len(chunk)
            if not self._charge_bytes(
                len(chunk),
                local_cap_exceeded=response_bytes > self._policy.max_response_bytes,
            ):
                raise _RelayAbort
            writer.write(chunk)
            await writer.drain()


__all__ = [
    "DEFAULT_MAX_CONNECTIONS",
    "DEFAULT_MAX_REQUESTS_PER_FETCH",
    "DEFAULT_MAX_TOTAL_BYTES_PER_FETCH",
    "DEFAULT_MAX_TUNNEL_BYTES",
    "MAX_HEADER_BLOCK_BYTES",
    "FetchBudget",
    "HostSSRFEgressProxy",
    "ProxyStats",
    "UpstreamConnector",
]
