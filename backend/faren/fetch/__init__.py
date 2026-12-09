"""Faren fetch package (SSRF validation, HTTP fetching, and snapshot storage)."""

from __future__ import annotations

from faren.fetch.http_fetcher import (
    FetchedDocument,
    FetchError,
    FetchErrorCode,
    Tier1HttpFetcher,
)
from faren.fetch.ssrf import (
    FAREN_DEV_LOOPBACK_ORIGINS_ENV,
    DNSResolver,
    FetchPolicy,
    ResolvedTarget,
    SSRFBlockedError,
    SystemDNSResolver,
    classify_ip_blocked,
    format_dev_loopback_allow,
    parse_dev_loopback_origins,
    validate_and_resolve_url,
)

__all__ = [
    "DNSResolver",
    "FAREN_DEV_LOOPBACK_ORIGINS_ENV",
    "FetchError",
    "FetchErrorCode",
    "FetchPolicy",
    "FetchedDocument",
    "ResolvedTarget",
    "SSRFBlockedError",
    "SystemDNSResolver",
    "Tier1HttpFetcher",
    "classify_ip_blocked",
    "format_dev_loopback_allow",
    "parse_dev_loopback_origins",
    "validate_and_resolve_url",
]
