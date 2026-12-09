"""Faren fetch package (SSRF validation, HTTP fetching, and snapshot storage)."""

from __future__ import annotations

from faren.fetch.http_fetcher import (
    FetchedDocument,
    FetchError,
    FetchErrorCode,
    Tier1HttpFetcher,
)
from faren.fetch.snapshot_store import (
    DEFAULT_MIN_KEEP_SNAPSHOTS,
    DEFAULT_RETENTION_DAYS,
    SAFE_SEGMENT_PATTERN,
    SnapshotMeta,
    SnapshotStore,
    select_snapshots_to_prune,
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
    "DEFAULT_MIN_KEEP_SNAPSHOTS",
    "DEFAULT_RETENTION_DAYS",
    "DNSResolver",
    "FAREN_DEV_LOOPBACK_ORIGINS_ENV",
    "FetchError",
    "FetchErrorCode",
    "FetchPolicy",
    "FetchedDocument",
    "ResolvedTarget",
    "SAFE_SEGMENT_PATTERN",
    "SSRFBlockedError",
    "SnapshotMeta",
    "SnapshotStore",
    "SystemDNSResolver",
    "Tier1HttpFetcher",
    "classify_ip_blocked",
    "format_dev_loopback_allow",
    "parse_dev_loopback_origins",
    "select_snapshots_to_prune",
    "validate_and_resolve_url",
]
