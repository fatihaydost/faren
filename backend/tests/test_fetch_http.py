"""Tests for SSRF-pinned Tier 1 httpx fetcher, real TLS SNI verification, and pagination."""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import gzip
import hashlib
import socket
import ssl
import struct
import zlib
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import trustme

from faren.fetch import (
    FetchedDocument,
    FetchError,
    FetchErrorCode,
    FetchPolicy,
    Tier1HttpFetcher,
)
from faren.fetch.http_fetcher import (
    FetchedDocument as ModuleFetchedDocument,
)
from faren.fetch.http_fetcher import (
    FetchError as ModuleFetchError,
)
from faren.fetch.http_fetcher import (
    Tier1HttpFetcher as ModuleTier1HttpFetcher,
)
from faren.sources.models import FetchPlan, NextLinkPagination, UrlTemplatePagination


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


class _ChunkedAsyncStream(httpx.AsyncByteStream):
    """Streaming byte body yielding pre-defined chunks with optional per-chunk delay."""

    def __init__(self, chunks: list[bytes], *, delay_s: float = 0.0) -> None:
        self._chunks = list(chunks)
        self._delay_s = delay_s
        self.chunks_yielded = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            if self._delay_s > 0:
                await asyncio.sleep(self._delay_s)
            self.chunks_yielded += 1
            yield chunk

    async def aclose(self) -> None:
        return None


def _build_gzip_with_large_comment(payload: bytes, comment_bytes: int) -> bytes:
    """Build a valid gzip stream whose compressed wire size is inflated via FCOMMENT."""
    compressor = zlib.compressobj(level=9, method=zlib.DEFLATED, wbits=-zlib.MAX_WBITS)
    deflated = compressor.compress(payload) + compressor.flush()
    # RFC 1952 header: ID1, ID2, CM=8 (deflate), FLG=0x10 (FCOMMENT), MTIME=0, XFL=0, OS=255.
    header = b"\x1f\x8b\x08\x10\x00\x00\x00\x00\x00\xff"
    comment = (b"C" * comment_bytes) + b"\x00"
    trailer = struct.pack("<II", zlib.crc32(payload) & 0xFFFFFFFF, len(payload) & 0xFFFFFFFF)
    return header + comment + deflated + trailer


async def _start_local_http_server(
    *,
    body: bytes = b"<html>ok</html>",
    content_type: str = "text/html; charset=utf-8",
    ssl_ctx: ssl.SSLContext | None = None,
) -> tuple[asyncio.Server, int, list[dict[str, str]]]:
    """Start an ephemeral local asyncio HTTP(S) server on 127.0.0.1:0."""
    recorded_requests: list[dict[str, str]] = []

    async def handle_client(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
        except (asyncio.IncompleteReadError, ConnectionError, TimeoutError, OSError):
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            return

        lines = raw_head.decode("iso-8859-1", errors="replace").split("\r\n")
        request_line = lines[0] if lines else ""
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                name, value = line.split(":", 1)
                headers[name.strip().lower()] = value.strip()
        recorded_requests.append({"request_line": request_line, **headers})

        response = (
            b"HTTP/1.1 200 OK\r\n"
            + f"Content-Type: {content_type}\r\n".encode("ascii")
            + f"Content-Length: {len(body)}\r\n".encode("ascii")
            + b"Connection: close\r\n\r\n"
            + body
        )
        writer.write(response)
        try:
            await writer.drain()
        except OSError:
            pass
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass

    server = await asyncio.start_server(handle_client, host="127.0.0.1", port=0, ssl=ssl_ctx)
    sockets = server.sockets
    assert sockets is not None and len(sockets) > 0
    port = int(sockets[0].getsockname()[1])
    return server, port, recorded_requests


async def test_fetcher_pins_resolved_ip_ignores_proxy_env_and_preserves_host_sni(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fetcher pins resolved IP, preserves Host & SNI, and ignores proxy env vars."""
    # Part 1: Real local HTTP server + trap proxy socket proves trust_env=False ignores proxies.
    proxy_hits: list[bytes] = []

    async def trap_proxy_handler(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            data = await asyncio.wait_for(reader.read(4096), timeout=1.0)
            proxy_hits.append(data)
        except (TimeoutError, OSError):
            pass
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass

    trap_proxy = await asyncio.start_server(trap_proxy_handler, host="127.0.0.1", port=0)
    assert trap_proxy.sockets is not None
    proxy_port = int(trap_proxy.sockets[0].getsockname()[1])

    http_server, server_port, server_requests = await _start_local_http_server(
        body=b"direct-ok",
        content_type="text/plain; charset=utf-8",
    )

    try:
        proxy_url = f"http://127.0.0.1:{proxy_port}"
        for env_name in (
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "http_proxy",
            "https_proxy",
            "all_proxy",
        ):
            monkeypatch.setenv(env_name, proxy_url)

        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", server_port)}))
        resolver = _MappingResolver({"fixture.example.test": ["127.0.0.1"]})
        real_fetcher = Tier1HttpFetcher(policy=policy, resolver=resolver)

        url = f"http://fixture.example.test:{server_port}/items?page=1"
        doc = await real_fetcher.fetch_url(url)

        assert proxy_hits == []
        assert len(server_requests) == 1
        assert server_requests[0]["request_line"] == "GET /items?page=1 HTTP/1.1"
        assert server_requests[0]["host"] == f"fixture.example.test:{server_port}"
        assert doc == FetchedDocument(
            url=url,
            status_code=200,
            content_type="text/plain; charset=utf-8",
            raw_bytes=b"direct-ok",
            sha256=hashlib.sha256(b"direct-ok").hexdigest(),
        )
        with pytest.raises(dataclasses.FrozenInstanceError):
            doc.status_code = 404  # type: ignore[misc]
    finally:
        http_server.close()
        await http_server.wait_closed()
        trap_proxy.close()
        await trap_proxy.wait_closed()

    # Part 2: MockTransport observes exact pinned IPv4/IPv6 URL, Host header, and sni_hostname.
    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        if request.url.path == "/blank-ct":
            return httpx.Response(200, content=b"bin-data")
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html; charset=utf-8"},
            content=b"<p>hello</p>",
        )

    mock_resolver = _MappingResolver(
        {
            "example.com": ["93.184.216.34"],
            "ipv6.example.test": ["2606:2800:220:1:248:1893:25c8:1946"],
        }
    )
    fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(),
        resolver=mock_resolver,
        transport=httpx.MockTransport(handler),
    )

    https_doc = await fetcher.fetch_url("https://Example.COM.:8443/news?q=1#frag")
    assert https_doc.url == "https://Example.COM.:8443/news?q=1#frag"
    assert https_doc.sha256 == hashlib.sha256(b"<p>hello</p>").hexdigest()
    req_https = seen_requests[0]
    assert str(req_https.url) == "https://93.184.216.34:8443/news?q=1"
    assert req_https.headers["host"] == "example.com:8443"
    assert req_https.extensions.get("sni_hostname") == "example.com"

    v6_doc = await fetcher.fetch_url("https://ipv6.example.test/v6")
    assert v6_doc.url == "https://ipv6.example.test/v6"
    req_v6 = seen_requests[1]
    assert str(req_v6.url) == "https://[2606:2800:220:1:248:1893:25c8:1946]/v6"
    assert req_v6.headers["host"] == "ipv6.example.test"
    assert req_v6.extensions.get("sni_hostname") == "ipv6.example.test"

    http_doc = await fetcher.fetch_url("http://example.com/blank-ct")
    assert http_doc.content_type == "application/octet-stream"
    req_http = seen_requests[2]
    assert str(req_http.url) == "http://93.184.216.34/blank-ct"
    assert req_http.headers["host"] == "example.com"
    assert "sni_hostname" not in req_http.extensions


async def test_fetcher_real_tls_sni_and_cert_hostname_verification() -> None:
    """Real local trustme TLS server verifies SNI + certificate hostname on pinned 127.0.0.1."""
    ca = trustme.CA()
    server_cert = ca.issue_cert("fixture.example.test")

    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_cert.configure_cert(server_ctx)

    received_sni: list[str | None] = []

    def on_sni(
        _ssl_sock: ssl.SSLObject,
        server_name: str | None,
        _ctx: ssl.SSLContext,
    ) -> None:
        received_sni.append(server_name)

    server_ctx.sni_callback = on_sni

    client_ctx = ssl.create_default_context()
    ca.configure_trust(client_ctx)

    tls_server, port, server_requests = await _start_local_http_server(
        body=b"<h1>tls-ok</h1>",
        content_type="text/html; charset=utf-8",
        ssl_ctx=server_ctx,
    )

    try:
        policy = FetchPolicy(dev_loopback_allow=frozenset({("127.0.0.1", port)}))
        resolver = _MappingResolver(
            {
                "fixture.example.test": ["127.0.0.1"],
                "wrong.example.test": ["127.0.0.1"],
            }
        )
        fetcher = Tier1HttpFetcher(policy=policy, resolver=resolver, verify=client_ctx)

        good_url = f"https://fixture.example.test:{port}/ok"
        doc = await fetcher.fetch_url(good_url)
        assert doc.url == good_url
        assert doc.status_code == 200
        assert doc.content_type == "text/html; charset=utf-8"
        assert doc.raw_bytes == b"<h1>tls-ok</h1>"
        assert doc.sha256 == hashlib.sha256(b"<h1>tls-ok</h1>").hexdigest()
        assert "fixture.example.test" in received_sni
        assert len(server_requests) == 1
        assert server_requests[0]["host"] == f"fixture.example.test:{port}"

        # Same fetcher, same pinned 127.0.0.1:<port>, mismatched hostname MUST fail TLS verify
        # (proves both cert hostname verification and no cross-SNI connection pool reuse).
        bad_url = f"https://wrong.example.test:{port}/ok"
        with pytest.raises(FetchError) as exc_info:
            await fetcher.fetch_url(bad_url)
        assert exc_info.value.code == "network_error"
        assert exc_info.value.url == bad_url
        assert exc_info.value.status_code is None
        assert "wrong.example.test" in received_sni
        assert len(server_requests) == 1
    finally:
        tls_server.close()
        await tls_server.wait_closed()


async def test_fetcher_revalidates_redirects_enforces_decoded_byte_cap_and_total_doc_timeout() -> (
    None
):
    """Redirect SSRF re-validation, gzip zip-bomb cap, slowloris timeout, HTTP errors, and tiers."""
    # 1. Redirects pointing to blocked SSRF targets (metadata, mapped IPv6, file://, //127.0.0.1)
    redirect_targets = [
        "http://169.254.169.254/latest/meta-data/",
        "http://[::ffff:169.254.169.254]/",
        "file:///etc/passwd",
        "//127.0.0.1/admin",
    ]
    for target in redirect_targets:
        called_urls: list[str] = []

        def redirect_handler(
            request: httpx.Request,
            loc: str = target,
            sink: list[str] = called_urls,
        ) -> httpx.Response:
            sink.append(str(request.url))
            return httpx.Response(302, headers={"Location": loc})

        fetcher = Tier1HttpFetcher(
            policy=FetchPolicy(),
            resolver=_MappingResolver({"public.example.test": ["93.184.216.34"]}),
            transport=httpx.MockTransport(redirect_handler),
        )
        with pytest.raises(FetchError) as exc_info:
            await fetcher.fetch_url("https://public.example.test/start")
        assert exc_info.value.code == "ssrf_blocked"
        assert len(called_urls) == 1

    # 2. Small gzipped payload whose decompressed size exceeds max_response_bytes
    decompressed_payload = b"Z" * 50_000
    compressed_bomb = gzip.compress(decompressed_payload)
    assert len(compressed_bomb) < 512

    def gzip_bomb_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={
                "Content-Encoding": "gzip",
                "Content-Length": str(len(compressed_bomb)),
                "Content-Type": "text/plain",
            },
            stream=_ChunkedAsyncStream([compressed_bomb]),
        )

    bomb_fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(max_response_bytes=1024),
        resolver=_MappingResolver({"bomb.example.test": ["93.184.216.34"]}),
        transport=httpx.MockTransport(gzip_bomb_handler),
    )
    with pytest.raises(FetchError) as bomb_exc:
        await bomb_fetcher.fetch_url("https://bomb.example.test/zip")
    assert bomb_exc.value.code == "response_too_large"
    assert bomb_exc.value.url == "https://bomb.example.test/zip"

    # 3. Trickle slowloris stream exceeding total_doc_timeout_s (while below read_timeout_s)
    def slowloris_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "text/plain"},
            stream=_ChunkedAsyncStream([b"x"] * 40, delay_s=0.025),
        )

    slow_fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(
            connect_timeout_s=5.0,
            read_timeout_s=5.0,
            total_doc_timeout_s=0.12,
        ),
        resolver=_MappingResolver({"slow.example.test": ["93.184.216.34"]}),
        transport=httpx.MockTransport(slowloris_handler),
    )
    with pytest.raises(FetchError) as timeout_exc:
        await slow_fetcher.fetch_url("https://slow.example.test/trickle")
    assert timeout_exc.value.code == "timeout"
    assert timeout_exc.value.url == "https://slow.example.test/trickle"

    # 4. HTTP 403 / 429 status errors
    for status in (403, 429):
        status_fetcher = Tier1HttpFetcher(
            policy=FetchPolicy(),
            resolver=_MappingResolver({"status.example.test": ["93.184.216.34"]}),
            transport=httpx.MockTransport(
                lambda _req, code=status: httpx.Response(code, content=b"denied")
            ),
        )
        with pytest.raises(FetchError) as status_exc:
            await status_fetcher.fetch_url("https://status.example.test/blocked")
        assert status_exc.value.code == "http_status"
        assert status_exc.value.status_code == status

    # 5. Unsupported FetchPlan tier ("browser") and invalid PDF magic rejection ("pdf")
    tier_fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(),
        resolver=_MappingResolver({"tier.example.test": ["93.184.216.34"]}),
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, content=b"never")),
    )
    browser_plan = FetchPlan(seed_urls=["https://tier.example.test/page"], tier="browser")
    with pytest.raises(FetchError) as tier_exc:
        await tier_fetcher.fetch_plan(browser_plan)
    assert tier_exc.value.code == "unsupported_tier"
    assert tier_exc.value.url == "https://tier.example.test/page"

    pdf_plan = FetchPlan(seed_urls=["https://tier.example.test/page"], tier="pdf")
    with pytest.raises(FetchError) as pdf_exc:
        await tier_fetcher.fetch_plan(pdf_plan)
    assert pdf_exc.value.code == "invalid_content_type"
    assert pdf_exc.value.url == "https://tier.example.test/page"


async def test_fetcher_follows_valid_redirects_revalidates_dns_rebinding_and_caps_hops() -> None:
    """Manual redirect loop handles 301/302/303/307/308, DNS rebinding, and max_redirects."""
    seen: list[tuple[str, str, str | None]] = []

    def multi_hop_handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            (
                str(request.url),
                request.headers["host"],
                request.extensions.get("sni_hostname"),
            )
        )
        path = request.url.path
        if path == "/step0":
            return httpx.Response(301, headers={"Location": "/step1"})
        if path == "/step1":
            return httpx.Response(307, headers={"Location": "https://other.example.test/step2"})
        if path == "/step2":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                content=b"<p>done</p>",
            )
        return httpx.Response(404)

    resolver = _MappingResolver(
        {
            "first.example.test": ["93.184.216.34"],
            "other.example.test": ["93.184.216.35"],
        }
    )
    fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(max_redirects=2),
        resolver=resolver,
        transport=httpx.MockTransport(multi_hop_handler),
    )

    doc = await fetcher.fetch_url("https://first.example.test/step0")
    assert doc.url == "https://other.example.test/step2"
    assert doc.raw_bytes == b"<p>done</p>"
    assert seen == [
        ("https://93.184.216.34/step0", "first.example.test", "first.example.test"),
        ("https://93.184.216.34/step1", "first.example.test", "first.example.test"),
        ("https://93.184.216.35/step2", "other.example.test", "other.example.test"),
    ]

    # Exceeding max_redirects -> too_many_redirects
    tight_fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(max_redirects=1),
        resolver=resolver,
        transport=httpx.MockTransport(multi_hop_handler),
    )
    with pytest.raises(FetchError) as loop_exc:
        await tight_fetcher.fetch_url("https://first.example.test/step0")
    assert loop_exc.value.code == "too_many_redirects"

    # max_redirects=0 rejects any redirect
    zero_redirect_fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(max_redirects=0),
        resolver=resolver,
        transport=httpx.MockTransport(multi_hop_handler),
    )
    with pytest.raises(FetchError) as zero_exc:
        await zero_redirect_fetcher.fetch_url("https://first.example.test/step0")
    assert zero_exc.value.code == "too_many_redirects"

    # Redirect missing Location header -> http_status
    no_loc_fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(),
        resolver=resolver,
        transport=httpx.MockTransport(lambda _req: httpx.Response(302)),
    )
    with pytest.raises(FetchError) as no_loc_exc:
        await no_loc_fetcher.fetch_url("https://first.example.test/missing-loc")
    assert no_loc_exc.value.code == "http_status"
    assert no_loc_exc.value.status_code == 302

    # Same-host redirect where DNS rebinds to private IP on hop 2 -> ssrf_blocked
    rebinding_resolver = _SequencedResolver([["93.184.216.34"], ["10.0.0.1"]])
    rebind_fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(),
        resolver=rebinding_resolver,
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(308, headers={"Location": "/hop2"})
        ),
    )
    with pytest.raises(FetchError) as rebind_exc:
        await rebind_fetcher.fetch_url("https://rebind.example.test/hop1")
    assert rebind_exc.value.code == "ssrf_blocked"
    assert len(rebinding_resolver.calls) == 2


async def test_fetcher_enforces_wire_byte_cap_content_length_and_network_errors() -> None:
    """Wire byte cap, Content-Length pre-check, DNS gaierror, and httpx errors map cleanly."""
    resolver = _MappingResolver({"cap.example.test": ["93.184.216.34"]})

    # 1. Content-Length pre-check fails fast without reading stream
    stream_cl = _ChunkedAsyncStream([b"a" * 2048])
    cl_fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(max_response_bytes=512),
        resolver=resolver,
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                200,
                headers={"Content-Length": "2048", "Content-Type": "text/plain"},
                stream=stream_cl,
            )
        ),
    )
    with pytest.raises(FetchError) as cl_exc:
        await cl_fetcher.fetch_url("https://cap.example.test/large-cl")
    assert cl_exc.value.code == "response_too_large"
    assert stream_cl.chunks_yielded == 0

    # 2. Wire-inflated gzip stream (tiny 5-byte decoded body, >1024 raw wire bytes via FCOMMENT)
    wire_inflated_gz = _build_gzip_with_large_comment(b"hello", comment_bytes=1500)
    assert len(wire_inflated_gz) > 1024
    wire_fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(max_response_bytes=1024),
        resolver=resolver,
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                200,
                headers={"Content-Encoding": "gzip", "Content-Type": "text/plain"},
                stream=_ChunkedAsyncStream([wire_inflated_gz]),
            )
        ),
    )
    with pytest.raises(FetchError) as wire_exc:
        await wire_fetcher.fetch_url("https://cap.example.test/wire-bloat")
    assert wire_exc.value.code == "response_too_large"

    # 3. Exact max_response_bytes boundary succeeds; max_response_bytes + 1 fails
    exact_fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(max_response_bytes=100),
        resolver=resolver,
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                200,
                headers={"Content-Type": "text/plain"},
                stream=_ChunkedAsyncStream([b"a" * 60, b"b" * 40]),
            )
        ),
    )
    exact_doc = await exact_fetcher.fetch_url("https://cap.example.test/exact-100")
    assert len(exact_doc.raw_bytes) == 100

    chunked_fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(max_response_bytes=100),
        resolver=resolver,
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                200,
                headers={"Content-Type": "text/plain"},
                stream=_ChunkedAsyncStream([b"a" * 60, b"b" * 41]),
            )
        ),
    )
    with pytest.raises(FetchError) as chunk_exc:
        await chunked_fetcher.fetch_url("https://cap.example.test/chunked")
    assert chunk_exc.value.code == "response_too_large"

    # 4. DNS socket.gaierror -> network_error
    dns_fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(),
        resolver=_MappingResolver({}),
        transport=httpx.MockTransport(lambda _req: httpx.Response(200)),
    )
    with pytest.raises(FetchError) as dns_exc:
        await dns_fetcher.fetch_url("https://missing.example.test/")
    assert dns_exc.value.code == "network_error"

    # 5. httpx.ConnectError -> network_error; httpx.ReadTimeout -> timeout
    def connect_err(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    def read_timeout(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("read timed out")

    err_fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(),
        resolver=resolver,
        transport=httpx.MockTransport(connect_err),
    )
    with pytest.raises(FetchError) as net_exc:
        await err_fetcher.fetch_url("https://cap.example.test/down")
    assert net_exc.value.code == "network_error"

    to_fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(),
        resolver=resolver,
        transport=httpx.MockTransport(read_timeout),
    )
    with pytest.raises(FetchError) as rt_exc:
        await to_fetcher.fetch_url("https://cap.example.test/slow")
    assert rt_exc.value.code == "timeout"


async def test_fetch_plan_static_http_feed_url_template_and_next_link_pagination() -> None:
    """fetch_plan supports static_http/feed, UrlTemplatePagination, and NextLinkPagination."""
    pages: dict[str, tuple[str, bytes]] = {
        "/feed.xml": ("application/rss+xml", b"<rss><channel></channel></rss>"),
        "/seed-a": ("text/html", b"<h1>A</h1>"),
        "/seed-b": ("text/html", b"<h1>B</h1>"),
        "/items?page=1": ("text/html", b"<ul><li>1</li></ul>"),
        "/items?page=2": ("text/html", b"<ul><li>2</li></ul>"),
        "/items?page=3": ("text/html", b"<ul><li>3</li></ul>"),
        "/list/1": (
            "text/html",
            b'<html><body><a class="next" href="/list/2">Next</a></body></html>',
        ),
        "/list/2": (
            "text/html",
            b'<html><body><a class="next" href="https://site.example.test/list/3">Next</a></body></html>',
        ),
        "/list/3": (
            "text/html",
            b'<html><body><a class="next">Disabled</a></body></html>',
        ),
        "/cycle/1": (
            "text/html",
            b'<html><body><a class="next" href="/cycle/2">Next</a></body></html>',
        ),
        "/cycle/2": (
            "text/html",
            b'<html><body><a class="next" href="/cycle/1#top">Back</a></body></html>',
        ),
        "/evil-next": (
            "text/html",
            b'<html><body><a class="next" href="http://169.254.169.254/latest">Trap</a></body></html>',
        ),
    }

    def site_handler(request: httpx.Request) -> httpx.Response:
        key = request.url.path
        if request.url.query:
            key = f"{key}?{request.url.query.decode('ascii')}"
        entry = pages.get(key)
        if entry is None:
            return httpx.Response(404)
        ct, body = entry
        return httpx.Response(200, headers={"Content-Type": ct}, content=body)

    fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(),
        resolver=_MappingResolver({"site.example.test": ["93.184.216.34"]}),
        transport=httpx.MockTransport(site_handler),
    )

    # 1. tier="feed", no pagination
    feed_docs = await fetcher.fetch_plan(
        FetchPlan(seed_urls=["https://site.example.test/feed.xml"], tier="feed")
    )
    assert len(feed_docs) == 1
    assert feed_docs[0].content_type == "application/rss+xml"

    # 2. Multi-seed without pagination capped by max_pages
    multi_docs = await fetcher.fetch_plan(
        FetchPlan(
            seed_urls=["https://site.example.test/seed-a", "https://site.example.test/seed-b"],
            tier="static_http",
            max_pages=1,
        )
    )
    assert [d.url for d in multi_docs] == ["https://site.example.test/seed-a"]

    # 3. UrlTemplatePagination capped by max_pages
    tpl_docs = await fetcher.fetch_plan(
        FetchPlan(
            seed_urls=["https://site.example.test/items?page=1"],
            tier="static_http",
            pagination=UrlTemplatePagination(
                template="https://site.example.test/items?page={page}",
                start_page=1,
                end_page=3,
            ),
            max_pages=2,
        )
    )
    assert [d.url for d in tpl_docs] == [
        "https://site.example.test/items?page=1",
        "https://site.example.test/items?page=2",
    ]

    # 4. NextLinkPagination follows relative and absolute links and stops when href missing
    next_docs = await fetcher.fetch_plan(
        FetchPlan(
            seed_urls=["https://site.example.test/list/1"],
            tier="static_http",
            pagination=NextLinkPagination(selector="a.next"),
            max_pages=5,
        )
    )
    assert [d.url for d in next_docs] == [
        "https://site.example.test/list/1",
        "https://site.example.test/list/2",
        "https://site.example.test/list/3",
    ]

    # 5. NextLinkPagination stops cleanly on cyclic links (including #fragment)
    cycle_docs = await fetcher.fetch_plan(
        FetchPlan(
            seed_urls=["https://site.example.test/cycle/1"],
            tier="static_http",
            pagination=NextLinkPagination(selector="a.next"),
            max_pages=5,
        )
    )
    assert [d.url for d in cycle_docs] == [
        "https://site.example.test/cycle/1",
        "https://site.example.test/cycle/2",
    ]

    # 6. NextLinkPagination re-validates extracted next link through SSRF
    with pytest.raises(FetchError) as evil_exc:
        await fetcher.fetch_plan(
            FetchPlan(
                seed_urls=["https://site.example.test/evil-next"],
                tier="static_http",
                pagination=NextLinkPagination(selector="a.next"),
                max_pages=5,
            )
        )
    assert evil_exc.value.code == "ssrf_blocked"


async def test_next_link_html_parsing_runs_off_event_loop_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NextLinkPagination offloads BeautifulSoup parsing via asyncio.to_thread."""
    import threading

    import faren.fetch.http_fetcher as http_fetcher_module

    event_loop_thread_id = threading.get_ident()
    extract_thread_ids: list[int] = []
    real_extract = http_fetcher_module._extract_next_link

    def _spy_extract(doc: FetchedDocument, selector: str) -> str | None:
        extract_thread_ids.append(threading.get_ident())
        return real_extract(doc, selector)

    monkeypatch.setattr(http_fetcher_module, "_extract_next_link", _spy_extract)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/p1":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                content=b'<html><body><a class="next" href="/p2">Next</a></body></html>',
            )
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            content=b"<html><body><p>Last</p></body></html>",
        )

    fetcher = Tier1HttpFetcher(
        policy=FetchPolicy(),
        resolver=_MappingResolver({"site.example.test": ["93.184.216.34"]}),
        transport=httpx.MockTransport(handler),
    )
    docs = await fetcher.fetch_plan(
        FetchPlan(
            seed_urls=["https://site.example.test/p1"],
            tier="static_http",
            pagination=NextLinkPagination(selector="a.next"),
            max_pages=3,
        )
    )
    assert [d.url for d in docs] == ["https://site.example.test/p1", "https://site.example.test/p2"]
    assert len(extract_thread_ids) == 2
    assert all(tid != event_loop_thread_id for tid in extract_thread_ids)


def test_fetch_module_exports_and_import_boundaries() -> None:
    """faren.fetch re-exports Tier 1 HTTP symbols and forbids API/LLM imports."""
    assert FetchError is ModuleFetchError
    assert FetchedDocument is ModuleFetchedDocument
    assert Tier1HttpFetcher is ModuleTier1HttpFetcher
    _code_ref: FetchErrorCode = "ssrf_blocked"
    assert _code_ref == "ssrf_blocked"

    fetch_dir = Path(__file__).resolve().parent.parent / "faren" / "fetch"
    forbidden_roots = {"openai", "anthropic"}

    for filename in ("__init__.py", "http_fetcher.py"):
        source = (fetch_dir / filename).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=filename)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden_roots
                    assert not alias.name.startswith("faren.api")
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden_roots
                assert not node.module.startswith("faren.api")
