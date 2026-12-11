"""SSRF-pinned Tier 1 HTTP fetcher with manual redirect validation and byte/time caps."""

from __future__ import annotations

import asyncio
import hashlib
import re
import ssl
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Literal, Protocol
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
from faren.sources.models import (
    FetchPlan,
    NextLinkPagination,
    UrlTemplatePagination,
    is_forbidden_secret_header_name,
)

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
    "secret_binding_error",
]

_SUPPORTED_TIERS: frozenset[str] = frozenset({"static_http", "feed", "pdf"})
_REDIRECT_STATUS_CODES: frozenset[int] = frozenset({301, 302, 303, 307, 308})
_DEFAULT_CONTENT_TYPE: str = "application/octet-stream"
_HEADER_NAME_RE: re.Pattern[str] = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
PDF_MAGIC_PREFIX: bytes = b"%PDF-"
PDF_MAGIC_SCAN_BYTES: int = 1024


class ResolvedSecretProtocol(Protocol):
    """Structural contract for a decrypted Tier 1 secret value (avoids storage import cycles)."""

    @property
    def name(self) -> str: ...

    @property
    def kind(self) -> str: ...

    @property
    def allowed_domains(self) -> frozenset[str]: ...

    @property
    def value(self) -> str: ...


class SecretResolverProtocol(Protocol):
    """Async secret resolver injected into ``Tier1HttpFetcher``."""

    async def resolve(self, name: str) -> ResolvedSecretProtocol | None: ...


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
        *,
        secret_resolver: SecretResolverProtocol | None = None,
        secrets_provider: Callable[[], Iterable[str]] | None = None,
    ) -> None:
        self._policy = policy
        self._resolver: DNSResolver = resolver if resolver is not None else SystemDNSResolver()
        self._transport = transport
        self._verify = verify
        self._secret_resolver = secret_resolver
        self._secrets_provider = secrets_provider

    def _scrub_text(self, text: str, extra_secrets: Iterable[str] = ()) -> str:
        from faren.llm.redaction import redact_secrets

        secrets_to_scrub: list[str] = list(extra_secrets)
        if self._secrets_provider is not None:
            try:
                secrets_to_scrub.extend(self._secrets_provider())
            except Exception:
                pass
        return redact_secrets(text, secrets_to_scrub)

    async def _resolve_hop0_secret_headers(
        self,
        target: ResolvedTarget,
        secret_header_refs: Mapping[str, str],
    ) -> dict[str, str]:
        """Resolve and authorize Tier 1 secret headers on hop 0 (fail-closed per M5 S3/C2)."""
        if not secret_header_refs:
            return {}
        if self._secret_resolver is None:
            raise FetchError(
                code="secret_binding_error",
                url=target.url,
                message="Secret resolver is not configured for authenticated Tier 1 source",
            )

        is_allowed_loopback = (target.pinned_ip, target.port) in self._policy.dev_loopback_allow
        if target.scheme != "https" and not is_allowed_loopback:
            raise FetchError(
                code="secret_binding_error",
                url=target.url,
                message=(
                    "Secret header injection requires https:// (plain http:// is blocked "
                    "outside configured dev loopback origins)"
                ),
            )

        resolved_headers: dict[str, str] = {}
        seen_lower: set[str] = set()
        target_host = target.host.lower()

        for header_name, secret_name in secret_header_refs.items():
            if _HEADER_NAME_RE.fullmatch(header_name) is None or is_forbidden_secret_header_name(
                header_name
            ):
                raise FetchError(
                    code="secret_binding_error",
                    url=target.url,
                    message=f"HTTP header {header_name!r} is forbidden for secret binding",
                )
            lower_header = header_name.lower()
            if lower_header in seen_lower:
                raise FetchError(
                    code="secret_binding_error",
                    url=target.url,
                    message=f"Duplicate secret header name {header_name!r}",
                )
            seen_lower.add(lower_header)

            try:
                resolved = await self._secret_resolver.resolve(secret_name)
            except Exception as exc:
                raise FetchError(
                    code="secret_binding_error",
                    url=target.url,
                    message=self._scrub_text(
                        f"Failed to resolve secret {secret_name!r}: {exc}",
                        resolved_headers.values(),
                    ),
                ) from exc

            if resolved is None:
                raise FetchError(
                    code="secret_binding_error",
                    url=target.url,
                    message=f"Referenced secret {secret_name!r} was not found",
                )

            is_cookie_header = lower_header == "cookie"
            if resolved.kind == "cookie":
                if not is_cookie_header:
                    raise FetchError(
                        code="secret_binding_error",
                        url=target.url,
                        message=(
                            f"Secret {secret_name!r} has kind='cookie' and can only bind to "
                            f"'Cookie' (got {header_name!r})"
                        ),
                    )
            elif resolved.kind == "header":
                if is_cookie_header:
                    raise FetchError(
                        code="secret_binding_error",
                        url=target.url,
                        message=(
                            f"Secret {secret_name!r} has kind='header' and cannot bind to 'Cookie'"
                        ),
                    )
            else:
                raise FetchError(
                    code="secret_binding_error",
                    url=target.url,
                    message=(
                        f"Secret {secret_name!r} has unsupported kind {resolved.kind!r} "
                        "for Tier 1 HTTP injection"
                    ),
                )

            secret_value = resolved.value
            if (
                not secret_value
                or not secret_value.strip()
                or "\r" in secret_value
                or "\n" in secret_value
                or "\x00" in secret_value
            ):
                raise FetchError(
                    code="secret_binding_error",
                    url=target.url,
                    message=f"Secret {secret_name!r} contains an invalid HTTP header value",
                )

            if target_host not in resolved.allowed_domains:
                raise FetchError(
                    code="secret_binding_error",
                    url=target.url,
                    message=(f"Secret {secret_name!r} is not authorized for host {target.host!r}"),
                )

            resolved_headers[header_name] = secret_value

        return resolved_headers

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

    async def fetch_url(
        self,
        url: str,
        *,
        secret_header_refs: Mapping[str, str] | None = None,
    ) -> FetchedDocument:
        """Fetch a single URL over an SSRF-pinned IP with manual redirects and Tier 1 auth."""
        current_url = url
        redirects_followed = 0
        hop0_origin: tuple[str, str, int] | None = None
        hop0_secret_headers: dict[str, str] = {}
        secrets_stripped = False

        try:
            async with asyncio.timeout(self._policy.total_doc_timeout_s):
                while True:
                    target = await self._resolve_target(current_url)
                    pinned_url = _build_pinned_url(target)
                    headers: dict[str, str] = {"Host": target.host_header}

                    current_origin = (target.scheme, target.host.lower(), target.port)
                    if redirects_followed == 0:
                        hop0_origin = current_origin
                        if secret_header_refs:
                            hop0_secret_headers = await self._resolve_hop0_secret_headers(
                                target,
                                secret_header_refs,
                            )
                            headers.update(hop0_secret_headers)
                    elif hop0_secret_headers:
                        if current_origin != hop0_origin:
                            secrets_stripped = True
                        if not secrets_stripped:
                            headers.update(hop0_secret_headers)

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
                                        url=self._scrub_text(
                                            current_url, hop0_secret_headers.values()
                                        ),
                                        status_code=status_code,
                                        message=(
                                            f"Redirect HTTP {status_code} response is missing "
                                            "a Location header"
                                        ),
                                    )
                                if redirects_followed >= self._policy.max_redirects:
                                    raise FetchError(
                                        code="too_many_redirects",
                                        url=self._scrub_text(
                                            current_url, hop0_secret_headers.values()
                                        ),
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
                                    url=self._scrub_text(current_url, hop0_secret_headers.values()),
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
            raw_msg = (
                str(exc) or f"Document fetch timed out after {self._policy.total_doc_timeout_s}s"
            )
            raise FetchError(
                code="timeout",
                url=self._scrub_text(current_url, hop0_secret_headers.values()),
                message=self._scrub_text(raw_msg, hop0_secret_headers.values()),
            ) from exc
        except (httpx.HTTPError, OSError) as exc:
            raw_msg = str(exc) or type(exc).__name__
            raise FetchError(
                code="network_error",
                url=self._scrub_text(current_url, hop0_secret_headers.values()),
                message=self._scrub_text(raw_msg, hop0_secret_headers.values()),
            ) from exc

    async def _fetch_plan_url(
        self,
        url: str,
        *,
        tier: str,
        secret_header_refs: Mapping[str, str] | None = None,
    ) -> FetchedDocument:
        doc = await self.fetch_url(url, secret_header_refs=secret_header_refs)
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

        secret_refs: Mapping[str, str] | None = plan.secret_header_refs or None
        pagination = plan.pagination
        if pagination is None:
            documents: list[FetchedDocument] = []
            for seed_url in plan.seed_urls[: plan.max_pages]:
                documents.append(
                    await self._fetch_plan_url(
                        seed_url,
                        tier=plan.tier,
                        secret_header_refs=secret_refs,
                    )
                )
            return documents

        if isinstance(pagination, UrlTemplatePagination):
            documents = []
            for page in range(pagination.start_page, pagination.end_page + 1):
                if len(documents) >= plan.max_pages:
                    break
                page_url = pagination.template.replace("{page}", str(page))
                documents.append(
                    await self._fetch_plan_url(
                        page_url,
                        tier=plan.tier,
                        secret_header_refs=secret_refs,
                    )
                )
            return documents

        if not isinstance(pagination, NextLinkPagination):
            raise FetchError(
                code="unsupported_tier",
                url=plan.seed_urls[0],
                message=f"Unsupported pagination strategy: {type(pagination).__name__}",
            )
        documents = []
        visited: set[str] = set()
        for seed_url in plan.seed_urls:
            next_url: str | None = seed_url
            while next_url is not None and len(documents) < plan.max_pages:
                visit_key = urldefrag(next_url).url
                if visit_key in visited:
                    break
                visited.add(visit_key)
                doc = await self._fetch_plan_url(
                    next_url,
                    tier=plan.tier,
                    secret_header_refs=secret_refs,
                )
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
    "ResolvedSecretProtocol",
    "SecretResolverProtocol",
    "Tier1HttpFetcher",
    "is_pdf_magic",
]
