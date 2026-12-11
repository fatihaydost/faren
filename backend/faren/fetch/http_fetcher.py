"""SSRF-pinned Tier 1 HTTP fetcher with manual redirect validation and byte/time caps."""

from __future__ import annotations

import asyncio
import hashlib
import ssl
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urldefrag, urljoin, urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup, Tag

from faren.fetch.ssrf import (
    DNSResolver,
    FetchPolicy,
    ResolvedTarget,
    SSRFBlockedError,
    SystemDNSResolver,
    validate_and_resolve_url,
)
from faren.sources.models import FetchPlan, NextLinkPagination, UrlTemplatePagination

FetchErrorCode = Literal[
    "ssrf_blocked",
    "http_status",
    "timeout",
    "network_error",
    "too_many_redirects",
    "response_too_large",
    "unsupported_tier",
    "browser_unavailable",
    "invalid_content_type",
]

_SUPPORTED_TIERS: frozenset[str] = frozenset({"static_http", "feed", "pdf"})
_REDIRECT_STATUS_CODES: frozenset[int] = frozenset({301, 302, 303, 307, 308})
_DEFAULT_CONTENT_TYPE: str = "application/octet-stream"
PDF_MAGIC_PREFIX: bytes = b"%PDF-"
PDF_MAGIC_SCAN_BYTES: int = 1024


def is_pdf_magic(raw_bytes: bytes) -> bool:
    """Return True when ``raw_bytes`` contains the PDF header magic within the first 1024 bytes."""
    return PDF_MAGIC_PREFIX in raw_bytes[:PDF_MAGIC_SCAN_BYTES]


class FetchError(Exception):
    """Structured error raised when Tier 1 HTTP fetching fails or is blocked."""

    def __init__(
        self,
        code: FetchErrorCode,
        url: str,
        message: str = "",
        *,
        status_code: int | None = None,
    ) -> None:
        self.code: FetchErrorCode = code
        self.url: str = url
        self.status_code: int | None = status_code
        self.message: str = message or code
        prefix = f"{code} (HTTP {status_code})" if status_code is not None else code
        super().__init__(f"{prefix} for {url!r}: {self.message}")


@dataclass(frozen=True)
class FetchedXHR:
    """Immutable network XHR/JSON payload captured alongside a browser-rendered document."""

    url: str
    method: str
    status_code: int
    content_type: str
    raw_bytes: bytes
    body_sha256: str


@dataclass(frozen=True)
class FetchedDocument:
    """Immutable single response captured by an acquisition fetcher."""

    url: str
    status_code: int
    content_type: str
    raw_bytes: bytes
    sha256: str
    captured_xhr: tuple[FetchedXHR, ...] = ()


class _BorrowedAsyncTransport(httpx.AsyncBaseTransport):
    """Non-owning wrapper so per-hop AsyncClient teardown does not close an injected transport."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        return None


def _build_pinned_url(target: ResolvedTarget) -> str:
    """Build the pinned-IP HTTP(S) URL while preserving path and query (dropping fragment)."""
    parsed = urlsplit(target.url)
    pinned_host = f"[{target.pinned_ip}]" if ":" in target.pinned_ip else target.pinned_ip
    default_port = 443 if target.scheme == "https" else 80
    netloc = pinned_host if target.port == default_port else f"{pinned_host}:{target.port}"
    path = parsed.path or "/"
    return urlunsplit((target.scheme, netloc, path, parsed.query, ""))


def _parse_content_length(header_value: str | None) -> int | None:
    """Parse a strictly non-negative integer Content-Length header, or return None."""
    if header_value is None:
        return None
    stripped = header_value.strip()
    if stripped and stripped.isascii() and stripped.isdigit():
        return int(stripped)
    return None


def _extract_next_link(doc: FetchedDocument, selector: str) -> str | None:
    """Extract and resolve the next-page URL from an HTML document via CSS selector."""
    soup = BeautifulSoup(doc.raw_bytes, "lxml")
    tag = soup.select_one(selector)
    if tag is None:
        return None

    raw_href = tag.get("href")
    if raw_href is None and tag.name != "a":
        nested = tag.find("a", href=True)
        if isinstance(nested, Tag):
            raw_href = nested.get("href")

    if not isinstance(raw_href, str):
        return None
    href = raw_href.strip()
    if not href:
        return None
    return urljoin(doc.url, href)


class Tier1HttpFetcher:
    """SSRF-pinned Tier 1 HTTP(S) fetcher with strict redirect, size, and deadline bounds."""

    def __init__(
        self,
        policy: FetchPolicy,
        resolver: DNSResolver | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        verify: ssl.SSLContext | bool = True,
    ) -> None:
        self._policy = policy
        self._resolver: DNSResolver = resolver if resolver is not None else SystemDNSResolver()
        self._transport = transport
        self._verify = verify

    def _create_client(self) -> httpx.AsyncClient:
        timeout = httpx.Timeout(
            connect=self._policy.connect_timeout_s,
            read=self._policy.read_timeout_s,
            write=self._policy.connect_timeout_s,
            pool=self._policy.connect_timeout_s,
        )
        transport: httpx.AsyncBaseTransport | None = (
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

    async def _resolve_target(self, url: str) -> ResolvedTarget:
        try:
            return await validate_and_resolve_url(
                url,
                policy=self._policy,
                resolver=self._resolver,
            )
        except SSRFBlockedError as exc:
            raise FetchError(code="ssrf_blocked", url=url, message=exc.reason) from exc

    async def _read_bounded_body(self, response: httpx.Response, url: str) -> bytes:
        max_bytes = self._policy.max_response_bytes
        declared_length = _parse_content_length(response.headers.get("content-length"))
        if declared_length is not None and declared_length > max_bytes:
            raise FetchError(
                code="response_too_large",
                url=url,
                message=(
                    f"Content-Length {declared_length} exceeds max_response_bytes ({max_bytes})"
                ),
            )

        chunks: list[bytes] = []
        decoded_bytes = 0
        async for chunk in response.aiter_bytes():
            if response.num_bytes_downloaded > max_bytes:
                raise FetchError(
                    code="response_too_large",
                    url=url,
                    message=f"Raw wire response exceeded max_response_bytes ({max_bytes})",
                )
            decoded_bytes += len(chunk)
            if decoded_bytes > max_bytes:
                raise FetchError(
                    code="response_too_large",
                    url=url,
                    message=f"Decoded response exceeded max_response_bytes ({max_bytes})",
                )
            chunks.append(chunk)

        if response.num_bytes_downloaded > max_bytes:
            raise FetchError(
                code="response_too_large",
                url=url,
                message=f"Raw wire response exceeded max_response_bytes ({max_bytes})",
            )

        return b"".join(chunks)

    async def fetch_url(self, url: str) -> FetchedDocument:
        """Fetch a single URL over an SSRF-validated pinned IP with manual redirect handling."""
        current_url = url
        redirects_followed = 0

        try:
            async with asyncio.timeout(self._policy.total_doc_timeout_s):
                while True:
                    target = await self._resolve_target(current_url)
                    pinned_url = _build_pinned_url(target)
                    headers = {"Host": target.host_header}
                    extensions: dict[str, object] = (
                        {"sni_hostname": target.host} if target.scheme == "https" else {}
                    )

                    async with self._create_client() as client:
                        async with client.stream(
                            "GET",
                            pinned_url,
                            headers=headers,
                            extensions=extensions,
                        ) as response:
                            status_code = response.status_code

                            if status_code in _REDIRECT_STATUS_CODES:
                                raw_location = response.headers.get("location")
                                if raw_location is None or not raw_location.strip(" \t"):
                                    raise FetchError(
                                        code="http_status",
                                        url=current_url,
                                        status_code=status_code,
                                        message=(
                                            f"Redirect HTTP {status_code} response is missing "
                                            "a Location header"
                                        ),
                                    )
                                if redirects_followed >= self._policy.max_redirects:
                                    raise FetchError(
                                        code="too_many_redirects",
                                        url=current_url,
                                        status_code=status_code,
                                        message=(
                                            f"Exceeded max_redirects ({self._policy.max_redirects})"
                                        ),
                                    )
                                current_url = urljoin(current_url, raw_location.strip(" \t"))
                                redirects_followed += 1
                                continue

                            if not (200 <= status_code < 300):
                                raise FetchError(
                                    code="http_status",
                                    url=current_url,
                                    status_code=status_code,
                                    message=f"Unexpected HTTP status {status_code}",
                                )

                            raw_bytes = await self._read_bounded_body(response, current_url)
                            content_type = (
                                response.headers.get("content-type", "").strip()
                                or _DEFAULT_CONTENT_TYPE
                            )
                            return FetchedDocument(
                                url=current_url,
                                status_code=status_code,
                                content_type=content_type,
                                raw_bytes=raw_bytes,
                                sha256=hashlib.sha256(raw_bytes).hexdigest(),
                            )
        except FetchError:
            raise
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise FetchError(
                code="timeout",
                url=current_url,
                message=str(exc)
                or f"Document fetch timed out after {self._policy.total_doc_timeout_s}s",
            ) from exc
        except (httpx.HTTPError, OSError) as exc:
            raise FetchError(
                code="network_error",
                url=current_url,
                message=str(exc) or type(exc).__name__,
            ) from exc

    async def _fetch_plan_url(self, url: str, *, tier: str) -> FetchedDocument:
        doc = await self.fetch_url(url)
        if tier == "pdf" and not is_pdf_magic(doc.raw_bytes):
            raise FetchError(
                code="invalid_content_type",
                url=doc.url,
                status_code=doc.status_code,
                message=(
                    "Expected PDF magic bytes (%PDF-) within the first "
                    f"{PDF_MAGIC_SCAN_BYTES} bytes of response body"
                ),
            )
        return doc

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        """Execute a declarative Tier 1/2 ``FetchPlan`` with bounded pagination."""
        if plan.tier not in _SUPPORTED_TIERS:
            raise FetchError(
                code="unsupported_tier",
                url=plan.seed_urls[0],
                message=(
                    f"Tier1HttpFetcher only supports tiers {sorted(_SUPPORTED_TIERS)!r}, "
                    f"got {plan.tier!r}"
                ),
            )

        pagination = plan.pagination
        if pagination is None:
            documents: list[FetchedDocument] = []
            for seed_url in plan.seed_urls[: plan.max_pages]:
                documents.append(await self._fetch_plan_url(seed_url, tier=plan.tier))
            return documents

        if isinstance(pagination, UrlTemplatePagination):
            documents = []
            for page in range(pagination.start_page, pagination.end_page + 1):
                if len(documents) >= plan.max_pages:
                    break
                page_url = pagination.template.replace("{page}", str(page))
                documents.append(await self._fetch_plan_url(page_url, tier=plan.tier))
            return documents

        assert isinstance(pagination, NextLinkPagination)
        documents = []
        visited: set[str] = set()
        for seed_url in plan.seed_urls:
            next_url: str | None = seed_url
            while next_url is not None and len(documents) < plan.max_pages:
                visit_key = urldefrag(next_url).url
                if visit_key in visited:
                    break
                visited.add(visit_key)
                doc = await self._fetch_plan_url(next_url, tier=plan.tier)
                visited.add(urldefrag(doc.url).url)
                documents.append(doc)
                if len(documents) >= plan.max_pages or plan.tier == "pdf":
                    break
                next_url = await asyncio.to_thread(_extract_next_link, doc, pagination.selector)
        return documents


__all__ = [
    "PDF_MAGIC_PREFIX",
    "PDF_MAGIC_SCAN_BYTES",
    "FetchError",
    "FetchErrorCode",
    "FetchedDocument",
    "FetchedXHR",
    "Tier1HttpFetcher",
    "is_pdf_magic",
]
