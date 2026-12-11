"""L1/L2 tests for the host-side SSRF egress proxy (ADR-001 Amendment 2, M4b C6/n4).

No test touches the real internet: public hostnames resolve through fake resolvers and every
upstream TCP connection is routed through an injected connector to local loopback servers.
"""

from __future__ import annotations

import asyncio
import socket
import ssl
import stat
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import trustme

from faren.browser.egress_proxy import (
    DEFAULT_MAX_REQUESTS_PER_FETCH,
    DEFAULT_MAX_TOTAL_BYTES_PER_FETCH,
    FetchBudget,
    HostSSRFEgressProxy,
    ProxyStats,
)
from faren.fetch.ssrf import FetchPolicy

PUBLIC_IP = "93.184.216.34"
PUBLIC_IP_2 = "93.184.216.35"
PUBLIC_IPV6 = "2606:4700::1111"


# --------------------------------------------------------------------------- fakes


class _MappingResolver:
    """Deterministic async DNS resolver backed by a hostname-to-IPs mapping."""

    def __init__(self, mapping: dict[str, list[str]]) -> None:
        self._mapping = {host.lower(): list(ips) for host, ips in mapping.items()}
        self.calls: list[tuple[str, int]] = []

    async def resolve(self, host: str, port: int) -> list[str]:
        self.calls.append((host, port))
        ips = self._mapping.get(host.lower())
        if ips is None:
            raise socket.gaierror(socket.EAI_NONAME, f"Unmapped host: {host}")
        return list(ips)


class _SequencedResolver:
    """Fake DNS resolver returning successive IP lists to simulate DNS rebinding."""

    def __init__(self, responses: list[list[str]]) -> None:
        self._responses = [list(item) for item in responses]
        self.calls: list[tuple[str, int]] = []

    async def resolve(self, host: str, port: int) -> list[str]:
        self.calls.append((host, port))
        idx = min(len(self.calls) - 1, len(self._responses) - 1)
        return list(self._responses[idx])


StreamPair = tuple[asyncio.StreamReader, asyncio.StreamWriter]


class _RoutingConnector:
    """Upstream connector mapping pinned ``(ip, port)`` pairs onto local loopback servers.

    Pairs absent from ``routes`` are refused so an unexpected upstream dial fails loudly.
    """

    def __init__(self, routes: dict[tuple[str, int], int] | None = None) -> None:
        self.routes: dict[tuple[str, int], int] = dict(routes or {})
        self.calls: list[tuple[str, int]] = []

    async def __call__(self, host: str, port: int) -> StreamPair:
        self.calls.append((host, port))
        local_port = self.routes.get((host, port))
        if local_port is None:
            raise ConnectionRefusedError(f"no test route for {(host, port)!r}")
        return await asyncio.open_connection("127.0.0.1", local_port)


@dataclass
class _Upstream:
    server: asyncio.Server
    port: int
    requests: list[bytes] = field(default_factory=list)
    connections: int = 0


async def _read_http_request(reader: asyncio.StreamReader) -> bytes:
    head = await reader.readuntil(b"\r\n\r\n")
    length = 0
    for line in head.split(b"\r\n")[1:]:
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1].strip())
    body = await reader.readexactly(length) if length else b""
    return head + body


def _http_response(body: bytes, status: str = "200 OK") -> bytes:
    return (
        f"HTTP/1.1 {status}\r\nContent-Type: text/plain\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    ).encode("ascii") + body


async def _start_http_upstream(
    body: bytes = b"upstream-ok", ssl_ctx: ssl.SSLContext | None = None
) -> _Upstream:
    upstream: _Upstream | None = None

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        assert upstream is not None
        upstream.connections += 1
        try:
            request = await _read_http_request(reader)
            upstream.requests.append(request)
            writer.write(_http_response(body))
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=ssl_ctx)
    port = server.sockets[0].getsockname()[1]
    upstream = _Upstream(server=server, port=port)
    return upstream


async def _start_echo_upstream() -> _Upstream:
    upstream: _Upstream | None = None

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        assert upstream is not None
        upstream.connections += 1
        try:
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        except ConnectionError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    upstream = _Upstream(server=server, port=port)
    return upstream


async def _close_upstream(upstream: _Upstream) -> None:
    upstream.server.close()
    await upstream.server.wait_closed()


async def _proxy_roundtrip(sock_path: Path, raw: bytes) -> bytes:
    reader, writer = await asyncio.open_unix_connection(str(sock_path))
    try:
        writer.write(raw)
        await writer.drain()
        async with asyncio.timeout(5.0):
            return await reader.read()
    finally:
        writer.close()


async def _open_tunnel(sock_path: Path, authority: str) -> tuple[bytes, StreamPair]:
    reader, writer = await asyncio.open_unix_connection(str(sock_path))
    writer.write(f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n\r\n".encode())
    await writer.drain()
    async with asyncio.timeout(5.0):
        head = await reader.readuntil(b"\r\n\r\n")
    return head, (reader, writer)


def _status(response: bytes) -> int:
    return int(response.split(b" ", 2)[1])


ProxyFactory = Callable[..., Awaitable[HostSSRFEgressProxy]]


@pytest.fixture
async def make_proxy(tmp_path: Path) -> AsyncIterator[ProxyFactory]:
    proxies: list[HostSSRFEgressProxy] = []
    run_dir = tmp_path / "run"
    run_dir.mkdir(mode=0o700)

    async def factory(**kwargs: object) -> HostSSRFEgressProxy:
        kwargs.setdefault("policy", FetchPolicy())
        kwargs.setdefault("resolver", _MappingResolver({}))
        proxy = HostSSRFEgressProxy(run_dir / f"egress-{len(proxies)}.sock", **kwargs)  # type: ignore[arg-type]
        await proxy.start()
        proxies.append(proxy)
        return proxy

    yield factory
    for proxy in proxies:
        await proxy.aclose()


# --------------------------------------------------------------------------- SSRF policy


@pytest.mark.parametrize(
    ("raw_request", "resolver_map", "expected_fragment"),
    [
        (b"GET http://127.0.0.1/ HTTP/1.1\r\n\r\n", {}, b"loopback"),
        (b"GET http://localhost/ HTTP/1.1\r\n\r\n", {"localhost": ["127.0.0.1"]}, b"loopback"),
        (b"GET http://10.0.0.1/ HTTP/1.1\r\n\r\n", {}, b"private"),
        (b"GET http://evil.test/ HTTP/1.1\r\n\r\n", {"evil.test": ["192.168.1.10"]}, b"private"),
        (
            b"GET http://169.254.169.254/latest/meta-data/ HTTP/1.1\r\n\r\n",
            {},
            b"link-local",
        ),
        (b"GET http://[64:ff9b::a00:1]/ HTTP/1.1\r\n\r\n", {}, b"nat64"),
        (b"GET http://100.64.0.1/ HTTP/1.1\r\n\r\n", {}, b"carrier-grade NAT"),
        (b"GET http://[::1]/ HTTP/1.1\r\n\r\n", {}, b"loopback"),
        (b"CONNECT 10.0.0.1:443 HTTP/1.1\r\n\r\n", {}, b"private"),
        (b"CONNECT 169.254.169.254:443 HTTP/1.1\r\n\r\n", {}, b"link-local"),
        (b"CONNECT [fd00::1]:443 HTTP/1.1\r\n\r\n", {}, b"private"),
        (
            b"GET http://public.test:8080/ HTTP/1.1\r\n\r\n",
            {"public.test": [PUBLIC_IP]},
            b"proxy port 8080 not allowed (only port 80 permitted for HTTP)",
        ),
        (
            b"GET http://public.test:443/ HTTP/1.1\r\n\r\n",
            {"public.test": [PUBLIC_IP]},
            b"proxy port 443 not allowed (only port 80 permitted for HTTP)",
        ),
        (
            b"GET http://public.test:22/ HTTP/1.1\r\n\r\n",
            {"public.test": [PUBLIC_IP]},
            b"proxy port 22 not allowed (only port 80 permitted for HTTP)",
        ),
    ],
)
async def test_proxy_blocks_loopback_private_metadata_nat64_cgnat_and_unlisted_ports(
    make_proxy: ProxyFactory,
    raw_request: bytes,
    resolver_map: dict[str, list[str]],
    expected_fragment: bytes,
) -> None:
    connector = _RoutingConnector()
    proxy = await make_proxy(resolver=_MappingResolver(resolver_map), connector=connector)

    response = await _proxy_roundtrip(proxy.sock_path, raw_request)

    assert _status(response) == 403
    assert expected_fragment in response
    assert connector.calls == []
    assert proxy.stats.blocked_requests == 1
    assert proxy.stats.allowed_requests == 0
    assert proxy.stats.total_bytes_transferred == 0


async def test_proxy_allows_exact_dev_loopback_origin_and_blocks_wrong_port(
    make_proxy: ProxyFactory,
) -> None:
    allowed = await _start_http_upstream(b"dev-fixture-ok")
    forbidden = await _start_http_upstream(b"must-never-be-served")
    try:
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", allowed.port)}))
        proxy = await make_proxy(
            policy=policy, resolver=_MappingResolver({"localhost": ["127.0.0.1"]})
        )

        ok = await _proxy_roundtrip(
            proxy.sock_path, f"GET http://127.0.0.1:{allowed.port}/a?b=1 HTTP/1.1\r\n\r\n".encode()
        )
        assert _status(ok) == 200
        assert ok.endswith(b"dev-fixture-ok")
        assert allowed.requests[0].startswith(b"GET /a?b=1 HTTP/1.1\r\n")
        assert f"Host: 127.0.0.1:{allowed.port}\r\n".encode() in allowed.requests[0]

        via_name = await _proxy_roundtrip(
            proxy.sock_path, f"GET http://localhost:{allowed.port}/ HTTP/1.1\r\n\r\n".encode()
        )
        assert _status(via_name) == 200

        blocked = await _proxy_roundtrip(
            proxy.sock_path, f"GET http://127.0.0.1:{forbidden.port}/ HTTP/1.1\r\n\r\n".encode()
        )
        assert _status(blocked) == 403
        assert forbidden.connections == 0
        assert proxy.stats.allowed_requests == 2
        assert proxy.stats.blocked_requests == 1
    finally:
        await _close_upstream(allowed)
        await _close_upstream(forbidden)


async def test_proxy_connect_port_allowlist_443_and_dev_loopback_only(
    make_proxy: ProxyFactory,
) -> None:
    echo = await _start_echo_upstream()
    dev_echo = await _start_echo_upstream()
    forbidden = await _start_echo_upstream()
    try:
        connector = _RoutingConnector(
            {
                (PUBLIC_IP, 443): echo.port,
                (PUBLIC_IPV6, 443): echo.port,
                (PUBLIC_IP, 8443): echo.port,
                (PUBLIC_IP, 80): echo.port,
                ("127.0.0.1", dev_echo.port): dev_echo.port,
                ("127.0.0.1", forbidden.port): forbidden.port,
            }
        )
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", dev_echo.port)}))
        proxy = await make_proxy(
            policy=policy,
            resolver=_MappingResolver({"public.test": [PUBLIC_IP]}),
            connector=connector,
        )

        for authority, expected_dial in (
            ("public.test:443", (PUBLIC_IP, 443)),
            (f"[{PUBLIC_IPV6}]:443", (PUBLIC_IPV6, 443)),
            (f"127.0.0.1:{dev_echo.port}", ("127.0.0.1", dev_echo.port)),
        ):
            head, (reader, writer) = await _open_tunnel(proxy.sock_path, authority)
            assert head == b"HTTP/1.1 200 Connection Established\r\n\r\n"
            assert connector.calls[-1] == expected_dial
            writer.write(b"ping-through-tunnel")
            await writer.drain()
            async with asyncio.timeout(5.0):
                assert await reader.readexactly(19) == b"ping-through-tunnel"
            writer.close()

        calls_before = len(connector.calls)
        for authority, port in (
            ("public.test:8443", 8443),
            ("public.test:80", 80),
            (f"127.0.0.1:{forbidden.port}", forbidden.port),
        ):
            response = await _proxy_roundtrip(
                proxy.sock_path, f"CONNECT {authority} HTTP/1.1\r\n\r\n".encode()
            )
            assert _status(response) == 403
            if port in (8443, 80):
                assert (
                    f"proxy port {port} not allowed (only port 443 permitted for CONNECT)".encode()
                    in response
                )
        assert len(connector.calls) == calls_before
        assert forbidden.connections == 0
    finally:
        for upstream in (echo, dev_echo, forbidden):
            await _close_upstream(upstream)


async def test_proxy_dns_rebinding_pins_validated_ip(make_proxy: ProxyFactory) -> None:
    upstream = await _start_http_upstream(b"pinned-ok")
    try:
        resolver = _SequencedResolver([[PUBLIC_IP], ["127.0.0.1"], ["127.0.0.1"]])
        connector = _RoutingConnector({(PUBLIC_IP, 80): upstream.port})
        proxy = await make_proxy(resolver=resolver, connector=connector)

        response = await _proxy_roundtrip(
            proxy.sock_path, b"GET http://rebind.test/x HTTP/1.1\r\nHost: rebind.test\r\n\r\n"
        )

        assert _status(response) == 200
        assert response.endswith(b"pinned-ok")
        assert resolver.calls == [("rebind.test", 80)]
        assert connector.calls == [(PUBLIC_IP, 80)]
        assert b"Host: rebind.test\r\n" in upstream.requests[0]

        # A second request re-validates; the rebinding answer is now refused before dialing.
        rebound = await _proxy_roundtrip(
            proxy.sock_path, b"GET http://rebind.test/x HTTP/1.1\r\n\r\n"
        )
        assert _status(rebound) == 403
        assert connector.calls == [(PUBLIC_IP, 80)]
    finally:
        await _close_upstream(upstream)


async def test_proxy_connect_tls_tunnel_via_trustme(make_proxy: ProxyFactory) -> None:
    ca = trustme.CA()
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ca.issue_cert("tls.test").configure_cert(server_ctx)
    client_ctx = ssl.create_default_context()
    ca.configure_trust(client_ctx)

    upstream = await _start_http_upstream(b"TLS_CONNECT_OK", ssl_ctx=server_ctx)
    try:
        connector = _RoutingConnector({(PUBLIC_IP, 443): upstream.port})
        proxy = await make_proxy(
            resolver=_MappingResolver({"tls.test": [PUBLIC_IP]}), connector=connector
        )

        head, (reader, writer) = await _open_tunnel(proxy.sock_path, "tls.test:443")
        assert head == b"HTTP/1.1 200 Connection Established\r\n\r\n"
        await writer.start_tls(client_ctx, server_hostname="tls.test")
        writer.write(b"GET /secure HTTP/1.1\r\nHost: tls.test\r\n\r\n")
        await writer.drain()
        async with asyncio.timeout(5.0):
            response = await reader.read()
        writer.close()

        assert _status(response) == 200
        assert response.endswith(b"TLS_CONNECT_OK")
        assert upstream.requests[0].startswith(b"GET /secure HTTP/1.1\r\n")
        assert proxy.stats.allowed_requests == 1
        assert proxy.stats.total_bytes_transferred > len(response)
        assert proxy.fetch_budget.bytes_used == proxy.stats.total_bytes_transferred
    finally:
        await _close_upstream(upstream)


# --------------------------------------------------------------------------- budgets


async def test_proxy_enforces_mandatory_per_fetch_request_and_total_byte_budgets(
    make_proxy: ProxyFactory,
) -> None:
    small = await _start_http_upstream(b"x" * 100)
    big = await _start_http_upstream(b"B" * 50_000)
    echo = await _start_echo_upstream()
    try:
        connector = _RoutingConnector(
            {(PUBLIC_IP, 80): small.port, (PUBLIC_IP_2, 80): big.port, (PUBLIC_IP, 443): echo.port}
        )
        resolver = _MappingResolver({"small.test": [PUBLIC_IP], "big.test": [PUBLIC_IP_2]})
        proxy = await make_proxy(
            policy=FetchPolicy(max_response_bytes=20_000),
            resolver=resolver,
            connector=connector,
            max_tunnel_bytes=4_000,
        )

        # Mandatory default budget is active from construction, without any reset call.
        assert proxy.fetch_budget.max_requests == DEFAULT_MAX_REQUESTS_PER_FETCH == 200
        assert proxy.fetch_budget.max_total_bytes == DEFAULT_MAX_TOTAL_BYTES_PER_FETCH
        assert DEFAULT_MAX_TOTAL_BYTES_PER_FETCH == 30 * 1024 * 1024

        # Request-count budget: the third request is refused with 429 before any dial.
        budget = proxy.reset_fetch_budget(max_requests=2)
        assert isinstance(budget, FetchBudget)
        get_small = b"GET http://small.test/ HTTP/1.1\r\n\r\n"
        assert _status(await _proxy_roundtrip(proxy.sock_path, get_small)) == 200
        assert _status(await _proxy_roundtrip(proxy.sock_path, get_small)) == 200
        refused = await _proxy_roundtrip(proxy.sock_path, get_small)
        assert _status(refused) == 429
        assert len(connector.calls) == 2
        assert small.connections == 2
        assert proxy.stats.budget_rejected_requests == 1

        # Per-response cap (policy.max_response_bytes): a 50 KB response is cut off at 20 KB.
        proxy.reset_fetch_budget()
        truncated = await _proxy_roundtrip(
            proxy.sock_path, b"GET http://big.test/ HTTP/1.1\r\n\r\n"
        )
        assert len(truncated) <= 20_000
        assert proxy.fetch_budget.bytes_used <= 20_000

        # Total fetch byte budget: once exhausted, the response is aborted and later
        # requests in the same fetch get 429 without dialing.
        proxy.reset_fetch_budget(max_total_bytes=5_000)
        cut = await _proxy_roundtrip(proxy.sock_path, b"GET http://big.test/ HTTP/1.1\r\n\r\n")
        assert len(cut) <= 5_000
        dials = len(connector.calls)
        after = await _proxy_roundtrip(proxy.sock_path, get_small)
        assert _status(after) == 429
        assert len(connector.calls) == dials

        # Request upload bytes count toward the budget: a body larger than what remains is 429.
        proxy.reset_fetch_budget(max_total_bytes=1_000)
        body = b"u" * 2_000
        upload = await _proxy_roundtrip(
            proxy.sock_path,
            b"POST http://small.test/up HTTP/1.1\r\nContent-Length: 2000\r\n\r\n" + body,
        )
        assert _status(upload) == 429
        assert len(connector.calls) == dials

        # Per-tunnel cap (max_tunnel_bytes): the tunnel is torn down after ~4 KB.
        proxy.reset_fetch_budget()
        head, (reader, writer) = await _open_tunnel(proxy.sock_path, "small.test:443")
        assert head.startswith(b"HTTP/1.1 200")
        writer.write(b"t" * 10_000)
        await writer.drain()
        async with asyncio.timeout(5.0):
            echoed = await reader.read()
        writer.close()
        assert len(echoed) < 4_000
        assert proxy.fetch_budget.bytes_used <= 4_000

        stats = proxy.stats
        assert isinstance(stats, ProxyStats)
        assert stats.budget_rejected_requests == 3
    finally:
        for upstream in (small, big, echo):
            await _close_upstream(upstream)


async def test_proxy_tunnel_idle_and_total_timeouts_close_tunnel(
    make_proxy: ProxyFactory,
) -> None:
    echo = await _start_echo_upstream()
    try:
        connector = _RoutingConnector({(PUBLIC_IP, 443): echo.port})
        resolver = _MappingResolver({"slow.test": [PUBLIC_IP]})
        idle_proxy = await make_proxy(
            resolver=resolver, connector=connector, tunnel_idle_timeout_s=0.2
        )
        _, (reader, writer) = await _open_tunnel(idle_proxy.sock_path, "slow.test:443")
        async with asyncio.timeout(3.0):
            assert await reader.read() == b""
        writer.close()

        total_proxy = await make_proxy(
            resolver=resolver,
            connector=connector,
            tunnel_idle_timeout_s=5.0,
            tunnel_max_duration_s=0.5,
        )
        _, (reader, writer) = await _open_tunnel(total_proxy.sock_path, "slow.test:443")
        loop = asyncio.get_running_loop()
        started = loop.time()
        async with asyncio.timeout(3.0):
            while True:
                try:
                    writer.write(b"keepalive")
                    await writer.drain()
                    chunk = await reader.read(65536)
                except ConnectionError:
                    break
                if not chunk:
                    break
                await asyncio.sleep(0.05)
        writer.close()
        assert loop.time() - started < 2.0
    finally:
        await _close_upstream(echo)


# --------------------------------------------------------------------------- parsing hardening


@pytest.mark.parametrize(
    ("raw_request", "expected_status"),
    [
        (
            b"POST http://public.test/ HTTP/1.1\r\nContent-Length: 4\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
            400,
        ),
        (b"POST http://public.test/ HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n", 400),
        (
            b"POST http://public.test/ HTTP/1.1\r\nContent-Length: 1\r\n"
            b"Content-Length: 2\r\n\r\nab",
            400,
        ),
        (b"POST http://public.test/ HTTP/1.1\r\nContent-Length: -1\r\n\r\n", 400),
        (b"POST http://public.test/ HTTP/1.1\r\nContent-Length: 1_0\r\n\r\n", 400),
        (b"GET http://user:pw@public.test/ HTTP/1.1\r\n\r\n", 400),
        (b"GET http://user@public.test/ HTTP/1.1\r\n\r\n", 400),
        (b"CONNECT user@public.test:443 HTTP/1.1\r\n\r\n", 400),
        (b"CONNECT public.test HTTP/1.1\r\n\r\n", 400),
        (b"CONNECT public.test:0443 HTTP/1.1\r\n\r\n", 400),
        (b"CONNECT public.test:99999 HTTP/1.1\r\n\r\n", 400),
        (b"CONNECT [::1:443 HTTP/1.1\r\n\r\n", 400),
        (b"CONNECT ::1:443 HTTP/1.1\r\n\r\n", 400),
        (b"GET /relative HTTP/1.1\r\n\r\n", 400),
        (b"GET https://public.test/ HTTP/1.1\r\n\r\n", 400),
        (b"GET ftp://public.test/ HTTP/1.1\r\n\r\n", 400),
        (b"GET http://public.test/ HTTP/2.0\r\n\r\n", 400),
        (b"GET  http://public.test/ HTTP/1.1\r\n\r\n", 400),
        (b"GET http://public.test/\x01 HTTP/1.1\r\n\r\n", 400),
        (b"GET http://public.test/ HTTP/1.1\r\nX-Evil: a\x00b\r\n\r\n", 400),
        (b"GET http://public.test/ HTTP/1.1\r\nX-Evil: a\rb\r\n\r\n", 400),
        (b"GET http://public.test/ HTTP/1.1\r\nBad Name: v\r\n\r\n", 400),
        (b"GET http://public.test/ HTTP/1.1\r\nX-A: 1\r\n folded\r\n\r\n", 400),
        (b"GET http://public.test/ HTTP/1.1\r\nNoColon\r\n\r\n", 400),
        (b"BREW http://public.test/ HTTP/1.1\r\n\r\n", 405),
        (b"TRACE http://public.test/ HTTP/1.1\r\n\r\n", 405),
    ],
)
async def test_proxy_rejects_malformed_and_smuggling_requests(
    make_proxy: ProxyFactory, raw_request: bytes, expected_status: int
) -> None:
    connector = _RoutingConnector()
    resolver = _MappingResolver({"public.test": [PUBLIC_IP]})
    proxy = await make_proxy(resolver=resolver, connector=connector)

    response = await _proxy_roundtrip(proxy.sock_path, raw_request)

    assert _status(response) == expected_status
    assert connector.calls == []
    assert resolver.calls == []


async def test_proxy_rejects_smuggling_oversized_headers_and_caps_concurrency(
    make_proxy: ProxyFactory,
) -> None:
    connector = _RoutingConnector()
    resolver = _MappingResolver({"public.test": [PUBLIC_IP]})
    proxy = await make_proxy(resolver=resolver, connector=connector, max_connections=2)

    smuggle = await _proxy_roundtrip(
        proxy.sock_path,
        b"POST http://public.test/ HTTP/1.1\r\nContent-Length: 5\r\n"
        b"Transfer-Encoding: chunked\r\n\r\n0\r\n\r\nGET http://10.0.0.1/ HTTP/1.1\r\n\r\n",
    )
    assert _status(smuggle) == 400

    oversized = await _proxy_roundtrip(
        proxy.sock_path,
        b"GET http://public.test/ HTTP/1.1\r\nX-Big: " + b"a" * (64 * 1024) + b"\r\n\r\n",
    )
    assert _status(oversized) == 431

    # Two idle connections occupy every slot; the third is refused immediately with 503.
    held = [await asyncio.open_unix_connection(str(proxy.sock_path)) for _ in range(2)]
    await asyncio.sleep(0.05)
    excess = await _proxy_roundtrip(proxy.sock_path, b"GET http://public.test/ HTTP/1.1\r\n\r\n")
    assert _status(excess) == 503
    assert proxy.stats.rejected_connections == 1
    for _, writer in held:
        writer.close()
    await asyncio.sleep(0.05)
    assert proxy.active_connections == 0

    assert connector.calls == []
    assert resolver.calls == []


# --------------------------------------------------------------------------- forwarding


async def test_proxy_forwards_post_body_overwrites_host_and_strips_hop_by_hop(
    make_proxy: ProxyFactory,
) -> None:
    upstream = await _start_http_upstream(b"created")
    try:
        connector = _RoutingConnector({(PUBLIC_IP, 80): upstream.port})
        proxy = await make_proxy(
            resolver=_MappingResolver({"api.test": [PUBLIC_IP]}), connector=connector
        )
        body = b'{"q": "faren"}'
        raw = (
            b"POST http://API.test/submit?x=1#frag HTTP/1.1\r\n"
            b"Host: evil.example\r\n"
            b"Proxy-Authorization: Basic c2VjcmV0\r\n"
            b"Proxy-Connection: keep-alive\r\n"
            b"Connection: keep-alive, X-Hop\r\n"
            b"Keep-Alive: timeout=5\r\n"
            b"Upgrade: websocket\r\n"
            b"X-Hop: drop-me\r\n"
            b"TE: trailers\r\n"
            b"X-Custom: keep-me\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
        )

        response = await _proxy_roundtrip(proxy.sock_path, raw)

        assert _status(response) == 200
        assert response.endswith(b"created")
        forwarded = upstream.requests[0]
        head, _, forwarded_body = forwarded.partition(b"\r\n\r\n")
        lines = head.split(b"\r\n")
        assert lines[0] == b"POST /submit?x=1 HTTP/1.1"
        names = [line.split(b":", 1)[0].lower() for line in lines[1:]]
        assert names.count(b"host") == 1
        assert b"Host: api.test" in lines
        assert b"Connection: close" in lines
        for dropped in (
            b"proxy-authorization",
            b"proxy-connection",
            b"keep-alive",
            b"upgrade",
            b"x-hop",
            b"te",
        ):
            assert dropped not in names
        assert names.count(b"connection") == 1
        assert b"X-Custom: keep-me" in lines
        assert b"Content-Type: application/json" in lines
        assert forwarded_body == body
        assert proxy.fetch_budget.requests_used == 1
        assert proxy.fetch_budget.bytes_used == len(body) + len(response)
    finally:
        await _close_upstream(upstream)


async def test_proxy_rejects_request_body_above_upload_cap(make_proxy: ProxyFactory) -> None:
    connector = _RoutingConnector()
    proxy = await make_proxy(
        resolver=_MappingResolver({"api.test": [PUBLIC_IP]}),
        connector=connector,
        max_request_body_bytes=10,
    )
    response = await _proxy_roundtrip(
        proxy.sock_path,
        b"POST http://api.test/ HTTP/1.1\r\nContent-Length: 11\r\n\r\n" + b"z" * 11,
    )
    assert _status(response) == 413
    assert connector.calls == []


async def test_proxy_upstream_dial_failure_returns_502(make_proxy: ProxyFactory) -> None:
    proxy = await make_proxy(
        resolver=_MappingResolver({"down.test": [PUBLIC_IP]}), connector=_RoutingConnector()
    )
    response = await _proxy_roundtrip(proxy.sock_path, b"GET http://down.test/ HTTP/1.1\r\n\r\n")
    assert _status(response) == 502


# --------------------------------------------------------------------------- lifecycle


async def test_proxy_socket_mode_and_clean_aclose(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir(mode=0o700)
    sock_path = run_dir / "egress.sock"
    proxy = HostSSRFEgressProxy(sock_path, policy=FetchPolicy(), resolver=_MappingResolver({}))
    await proxy.start()
    try:
        mode = sock_path.stat().st_mode
        assert stat.S_ISSOCK(mode)
        assert stat.S_IMODE(mode) == 0o666
        assert proxy.sock_path == sock_path

        with pytest.raises(RuntimeError):
            await proxy.start()

        reader, writer = await asyncio.open_unix_connection(str(sock_path))
        await asyncio.sleep(0.05)
        assert proxy.active_connections == 1
    finally:
        async with asyncio.timeout(5.0):
            await proxy.aclose()

    assert not sock_path.exists()
    assert proxy.active_connections == 0
    async with asyncio.timeout(2.0):
        assert await reader.read() == b""
    writer.close()
    await proxy.aclose()  # idempotent

    async with HostSSRFEgressProxy(
        sock_path, policy=FetchPolicy(), resolver=_MappingResolver({})
    ) as ctx_proxy:
        assert sock_path.exists()
        assert ctx_proxy.active_connections == 0
    assert not sock_path.exists()


def test_fetch_budget_rejects_invalid_limits() -> None:
    with pytest.raises(ValueError):
        FetchBudget(max_requests=0, max_total_bytes=1)
    with pytest.raises(ValueError):
        FetchBudget(max_requests=1, max_total_bytes=0)
    budget = FetchBudget(max_requests=1, max_total_bytes=10)
    assert budget.try_consume_request() is True
    assert budget.try_consume_request() is False
    assert budget.try_consume_bytes(10) is True
    assert budget.try_consume_bytes(1) is False
    assert budget.bytes_used == 10
