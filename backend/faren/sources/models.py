"""Core source fetch plan, snapshot bundle, and immutable SourceSpec contracts."""

from __future__ import annotations

import posixpath
import re
from pathlib import PurePosixPath, PureWindowsPath
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from faren.records.models import (
    DISALLOWED_KEY_FIELD_TYPES,
    Expectations,
    RecordSchema,
    is_valid_http_url,
)
from faren.time import UtcDatetime

FetchTier = Literal["static_http", "feed", "pdf", "browser"]
BrowserActionKind = Literal["wait_for", "click", "scroll", "fill"]
LearningCategory = Literal["dom", "fetch", "parsing", "quirk"]
SpecAuthor = Literal["explore", "repair", "manual", "rollback"]

MAX_PAGES_LIMIT: int = 50
MAX_BROWSER_ACTIONS: int = 12
MAX_ACTIVE_LEARNINGS: int = 20
MAX_SUMMARY_LENGTH: int = 500
MAX_LEARNING_NOTE_LENGTH: int = 400
MAX_RETIRED_REASON_LENGTH: int = 300

_SHA256_HEX_RE: re.Pattern[str] = re.compile(r"[0-9a-fA-F]{64}")
_HEADER_NAME_RE: re.Pattern[str] = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
_HTTP_METHOD_RE: re.Pattern[str] = re.compile(r"[A-Z][A-Z0-9_-]*")
_BUILTIN_ID_RE: re.Pattern[str] = re.compile(r"[a-z][a-z0-9_-]{0,63}")
_WINDOWS_DRIVE_PREFIX_RE: re.Pattern[str] = re.compile(r"^[A-Za-z]:")


def _reject_bool(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Boolean value is not allowed for integer field")
    return value


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    return value


def _validate_http_url(value: str, field_name: str) -> str:
    if not is_valid_http_url(value):
        raise ValueError(f"{field_name} {value!r} must be an absolute http:// or https:// URL")
    return value


def _validate_sha256_hex(value: str, field_name: str) -> str:
    if _SHA256_HEX_RE.fullmatch(value) is None:
        raise ValueError(f"{field_name} must be a 64-character hexadecimal SHA-256 digest")
    return value


def validate_relative_snapshot_path(value: str) -> str:
    """Validate that ``value`` is a strictly relative, normalized POSIX path."""
    if not isinstance(value, str):
        raise ValueError("raw_bytes_path must be a string")
    if not value or not value.strip():
        raise ValueError("raw_bytes_path must not be empty or whitespace-only")
    if value != value.strip():
        raise ValueError("raw_bytes_path must not have leading or trailing whitespace")
    if "\x00" in value:
        raise ValueError("raw_bytes_path must not contain NUL bytes")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError("raw_bytes_path must not contain control characters")
    if "\\" in value:
        raise ValueError("raw_bytes_path must use POSIX '/' separators (backslashes forbidden)")
    if value.startswith("/"):
        raise ValueError("raw_bytes_path must be relative (leading '/' is forbidden)")
    if _WINDOWS_DRIVE_PREFIX_RE.match(value) is not None or PureWindowsPath(value).drive:
        raise ValueError("raw_bytes_path must not contain a Windows drive prefix")

    segments = value.split("/")
    for segment in segments:
        if not segment or not segment.strip():
            raise ValueError("raw_bytes_path must not contain empty or whitespace-only segments")
        if segment in {".", ".."}:
            raise ValueError("raw_bytes_path must be normalized and must not contain '.' or '..'")

    if PurePosixPath(value).is_absolute() or posixpath.normpath(value) != value:
        raise ValueError("raw_bytes_path must be a normalized relative POSIX path")

    return value


def _validate_raw_bytes_path(value: str) -> str:
    return validate_relative_snapshot_path(value)


class BrowserAction(BaseModel):
    """Declarative bounded interaction executed by the isolated browser tier."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: BrowserActionKind
    selector: str | None = None
    value: str | None = None
    timeout_ms: int = Field(default=5_000, ge=1, le=60_000)

    @field_validator("timeout_ms", mode="before")
    @classmethod
    def _validate_timeout_not_bool(cls, value: Any) -> Any:
        return _reject_bool(value)

    @field_validator("selector")
    @classmethod
    def _validate_selector_non_blank(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "selector")
        return value

    @model_validator(mode="after")
    def _validate_action_requirements(self) -> BrowserAction:
        if self.action in {"click", "fill"} and self.selector is None:
            raise ValueError(f"BrowserAction {self.action!r} requires a non-empty selector")
        if self.action == "fill" and self.value is None:
            raise ValueError("BrowserAction 'fill' requires a value")
        return self


class NextLinkPagination(BaseModel):
    """Pagination strategy that follows a CSS selector to the next page link."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["next_link"] = "next_link"
    selector: str = Field(..., min_length=1)

    @field_validator("selector")
    @classmethod
    def _validate_selector_non_blank(cls, value: str) -> str:
        return _require_non_blank(value, "selector")


_FORBIDDEN_SECRET_HEADERS: frozenset[str] = frozenset(
    {
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
        "keep-alive",
        "te",
        "trailer",
        "upgrade",
        "expect",
    }
)


def is_forbidden_secret_header_name(header_name: str) -> bool:
    """Return True when ``header_name`` is a hop-by-hop/framing/proxy header forbidden for auth."""
    lower = header_name.strip().lower()
    return lower in _FORBIDDEN_SECRET_HEADERS or lower.startswith("proxy-")


class UrlTemplatePagination(BaseModel):
    """Pagination strategy expanding an absolute URL template with ``{page}``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["url_template"] = "url_template"
    template: str = Field(..., min_length=1)
    start_page: int = Field(default=1, ge=0)
    end_page: int = Field(default=5, ge=0)

    @field_validator("start_page", "end_page", mode="before")
    @classmethod
    def _validate_page_bounds_not_bool(cls, value: Any) -> Any:
        return _reject_bool(value)

    @field_validator("template")
    @classmethod
    def _validate_template_placeholder_and_url(cls, value: str) -> str:
        if "{page}" not in value:
            raise ValueError("UrlTemplatePagination.template must contain '{page}' placeholder")
        # M5 m2 / I3: Forbid {page}, userinfo '@', or backslash inside scheme/authority.
        scheme_sep = value.find("://")
        if scheme_sep <= 0:
            raise ValueError(
                f"UrlTemplatePagination.template {value!r} must resolve to an absolute "
                "http:// or https:// URL"
            )
        after_scheme = value[scheme_sep + 3 :]
        authority_end = len(after_scheme)
        for sep in ("/", "?", "#"):
            idx = after_scheme.find(sep)
            if idx != -1 and idx < authority_end:
                authority_end = idx
        raw_authority = after_scheme[:authority_end]
        if (
            "{page}" in value[:scheme_sep]
            or "{page}" in raw_authority
            or "@" in raw_authority
            or "\\" in raw_authority
        ):
            raise ValueError(
                "UrlTemplatePagination.template must keep '{page}' strictly in the path, "
                "query, or fragment (never in scheme or host/authority)"
            )
        sample_one = value.replace("{page}", "1")
        sample_two = value.replace("{page}", "2")
        if not is_valid_http_url(sample_one) or not is_valid_http_url(sample_two):
            raise ValueError(
                f"UrlTemplatePagination.template {value!r} must resolve to an absolute "
                "http:// or https:// URL"
            )
        parsed_one = urlsplit(sample_one)
        parsed_two = urlsplit(sample_two)
        if parsed_one.scheme != parsed_two.scheme or parsed_one.netloc != parsed_two.netloc:
            raise ValueError(
                "UrlTemplatePagination.template must not alter scheme, host, or port across pages"
            )
        return value

    @model_validator(mode="after")
    def _validate_page_order(self) -> UrlTemplatePagination:
        if self.end_page < self.start_page:
            raise ValueError("end_page must be greater than or equal to start_page")
        return self


PaginationRule = Annotated[
    NextLinkPagination | UrlTemplatePagination,
    Field(discriminator="kind"),
]


class FetchPlan(BaseModel):
    """Declarative host-executed fetch specification for a monitored source (spec §3.1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    seed_urls: list[str] = Field(..., min_length=1)
    tier: FetchTier = "static_http"
    pagination: PaginationRule | None = None
    max_pages: int = Field(default=1, ge=1, le=MAX_PAGES_LIMIT)
    detail_link_selector: str | None = None
    actions: list[BrowserAction] = Field(default_factory=list, max_length=MAX_BROWSER_ACTIONS)
    secret_header_refs: dict[str, str] = Field(default_factory=dict)

    @field_validator("max_pages", mode="before")
    @classmethod
    def _validate_max_pages_not_bool(cls, value: Any) -> Any:
        return _reject_bool(value)

    @field_validator("seed_urls")
    @classmethod
    def _validate_seed_urls(cls, urls: list[str]) -> list[str]:
        return [_validate_http_url(url, "seed_urls item") for url in urls]

    @field_validator("detail_link_selector")
    @classmethod
    def _validate_detail_link_selector(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "detail_link_selector")
        return value

    @field_validator("secret_header_refs")
    @classmethod
    def _validate_secret_header_refs(cls, refs: dict[str, str]) -> dict[str, str]:
        seen_lower: set[str] = set()
        for header_name, secret_ref in refs.items():
            if _HEADER_NAME_RE.fullmatch(header_name) is None:
                raise ValueError(f"Invalid HTTP header name {header_name!r} in secret_header_refs")
            if is_forbidden_secret_header_name(header_name):
                raise ValueError(f"HTTP header {header_name!r} is forbidden in secret_header_refs")
            lower_name = header_name.lower()
            if lower_name in seen_lower:
                raise ValueError(
                    f"Duplicate HTTP header name (case-insensitive) {header_name!r} "
                    "in secret_header_refs"
                )
            seen_lower.add(lower_name)

            if not secret_ref or any(
                ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in secret_ref
            ):
                raise ValueError(
                    f"Secret reference for header {header_name!r} must be a non-empty "
                    "token without whitespace or control characters"
                )
        return refs

    @model_validator(mode="after")
    def _validate_tier_constraints(self) -> FetchPlan:
        if self.tier == "browser" and self.secret_header_refs:
            raise ValueError(
                "secret_header_refs is forbidden when tier is 'browser' "
                "(v1 supports Tier 1 HTTP authentication only per spec §1.3 & ADR-001)"
            )
        return self


class CapturedXHR(BaseModel):
    """Network XHR/JSON payload captured alongside a browser-rendered snapshot document."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str
    method: str = Field(default="GET", min_length=1, pattern=r"^[A-Z][A-Z0-9_-]*$")
    status_code: int = Field(..., ge=100, le=599)
    content_type: str = Field(..., min_length=1)
    body_sha256: str = Field(..., pattern=r"^[0-9a-fA-F]{64}$")
    raw_bytes_path: str = Field(..., min_length=1)

    @field_validator("status_code", mode="before")
    @classmethod
    def _validate_status_code_not_bool(cls, value: Any) -> Any:
        return _reject_bool(value)

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        return _validate_http_url(value, "CapturedXHR.url")

    @field_validator("method")
    @classmethod
    def _validate_method(cls, value: str) -> str:
        if _HTTP_METHOD_RE.fullmatch(value) is None:
            raise ValueError(f"CapturedXHR.method {value!r} must be an uppercase HTTP method token")
        return value

    @field_validator("content_type")
    @classmethod
    def _validate_content_type(cls, value: str) -> str:
        return _require_non_blank(value, "content_type")

    @field_validator("body_sha256")
    @classmethod
    def _validate_body_sha256(cls, value: str) -> str:
        return _validate_sha256_hex(value, "body_sha256")

    @field_validator("raw_bytes_path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        return _validate_raw_bytes_path(value)


class SnapshotDoc(BaseModel):
    """Single immutable fetched document within a ``SnapshotBundle`` (spec §3.2)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str
    content_type: str = Field(..., min_length=1)
    status_code: int = Field(..., ge=100, le=599)
    sha256: str = Field(..., pattern=r"^[0-9a-fA-F]{64}$")
    raw_bytes_path: str = Field(..., min_length=1)
    captured_xhr: list[CapturedXHR] = Field(default_factory=list)

    @field_validator("status_code", mode="before")
    @classmethod
    def _validate_status_code_not_bool(cls, value: Any) -> Any:
        return _reject_bool(value)

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        return _validate_http_url(value, "SnapshotDoc.url")

    @field_validator("content_type")
    @classmethod
    def _validate_content_type(cls, value: str) -> str:
        return _require_non_blank(value, "content_type")

    @field_validator("sha256")
    @classmethod
    def _validate_sha256(cls, value: str) -> str:
        return _validate_sha256_hex(value, "sha256")

    @field_validator("raw_bytes_path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        return _validate_raw_bytes_path(value)


class SnapshotBundle(BaseModel):
    """Immutable multi-document bundle produced by executing a ``FetchPlan`` (spec §3.2)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    bundle_id: str = Field(..., min_length=1)
    source_id: str = Field(..., min_length=1)
    fetched_at: UtcDatetime
    documents: list[SnapshotDoc] = Field(..., min_length=1)

    @field_validator("bundle_id")
    @classmethod
    def _validate_bundle_id(cls, value: str) -> str:
        return _require_non_blank(value, "bundle_id")

    @field_validator("source_id")
    @classmethod
    def _validate_source_id(cls, value: str) -> str:
        return _require_non_blank(value, "source_id")


class Learning(BaseModel):
    """Concise technical note attached to a ``SourceSpec`` by Explorer or Repairer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(..., min_length=1)
    note: str = Field(..., min_length=1, max_length=MAX_LEARNING_NOTE_LENGTH)
    category: LearningCategory = "dom"
    active: bool = True
    retired_reason: str | None = Field(default=None, max_length=MAX_RETIRED_REASON_LENGTH)

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        return _require_non_blank(value, "id")

    @field_validator("note")
    @classmethod
    def _validate_note(cls, value: str) -> str:
        return _require_non_blank(value, "note")

    @field_validator("retired_reason")
    @classmethod
    def _validate_retired_reason(cls, value: str | None) -> str | None:
        if value is not None:
            return _require_non_blank(value, "retired_reason")
        return value

    @model_validator(mode="after")
    def _validate_retirement_consistency(self) -> Learning:
        if self.active and self.retired_reason is not None:
            raise ValueError("Active learning must not specify retired_reason")
        return self


class BuiltinExtractorRef(BaseModel):
    """Reference to a statically registered built-in Python extractor (spec §3.1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["builtin"] = "builtin"
    builtin_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        pattern=r"^[a-z][a-z0-9_-]{0,63}$",
    )

    @field_validator("builtin_id")
    @classmethod
    def _validate_builtin_id(cls, value: str) -> str:
        if _BUILTIN_ID_RE.fullmatch(value) is None:
            raise ValueError(f"builtin_id {value!r} must match ^[a-z][a-z0-9_-]{{0,63}}$")
        return value


class ExtractorCode(BaseModel):
    """Stateless Python extractor source executed inside an isolated sandbox (spec §3.1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["code"] = "code"
    source: str = Field(..., min_length=1)

    @field_validator("source")
    @classmethod
    def _validate_source_non_blank(cls, value: str) -> str:
        return _require_non_blank(value, "source")


ExtractorSpec = Annotated[
    BuiltinExtractorRef | ExtractorCode,
    Field(discriminator="kind"),
]


class SourceSpec(BaseModel):
    """Immutable versioned specification defining how a source is fetched and extracted."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = Field(default=1, ge=1)
    fetch_plan: FetchPlan
    record_schema: RecordSchema
    record_key: list[str] = Field(..., min_length=1)
    expectations: Expectations = Field(default_factory=Expectations)
    extractor: ExtractorSpec
    learnings: list[Learning] = Field(default_factory=list)
    author: SpecAuthor = "explore"
    summary: str = Field(default="", max_length=MAX_SUMMARY_LENGTH)

    @field_validator("version", mode="before")
    @classmethod
    def _validate_version_not_bool(cls, value: Any) -> Any:
        return _reject_bool(value)

    @model_validator(mode="after")
    def _validate_record_key_and_learnings(self) -> SourceSpec:
        fields_by_name = self.record_schema.field_map()
        seen_keys: set[str] = set()
        for key_field in self.record_key:
            if key_field in seen_keys:
                raise ValueError(f"record_key contains duplicate field {key_field!r}")
            seen_keys.add(key_field)

            field_def = fields_by_name.get(key_field)
            if field_def is None:
                raise ValueError(f"record_key field {key_field!r} is not defined in record_schema")
            if not field_def.required:
                raise ValueError(f"record_key field {key_field!r} must be a required schema field")
            if field_def.type in DISALLOWED_KEY_FIELD_TYPES:
                raise ValueError(
                    f"record_key field {key_field!r} has disallowed type {field_def.type!r} "
                    "(float and bool fields are forbidden in record_key)"
                )

        seen_learning_ids: set[str] = set()
        duplicate_learning_ids: set[str] = set()
        active_count = 0
        for learning in self.learnings:
            if learning.id in seen_learning_ids:
                duplicate_learning_ids.add(learning.id)
            seen_learning_ids.add(learning.id)
            if learning.active:
                active_count += 1

        if duplicate_learning_ids:
            dup_list = ", ".join(sorted(duplicate_learning_ids))
            raise ValueError(f"Duplicate learning IDs in SourceSpec: {dup_list}")

        if active_count > MAX_ACTIVE_LEARNINGS:
            raise ValueError(
                f"SourceSpec allows at most {MAX_ACTIVE_LEARNINGS} active learnings, "
                f"got {active_count}"
            )

        return self


__all__ = [
    "MAX_ACTIVE_LEARNINGS",
    "MAX_BROWSER_ACTIONS",
    "MAX_LEARNING_NOTE_LENGTH",
    "MAX_PAGES_LIMIT",
    "MAX_RETIRED_REASON_LENGTH",
    "MAX_SUMMARY_LENGTH",
    "BrowserAction",
    "BrowserActionKind",
    "BuiltinExtractorRef",
    "CapturedXHR",
    "ExtractorCode",
    "ExtractorSpec",
    "FetchPlan",
    "FetchTier",
    "Learning",
    "LearningCategory",
    "NextLinkPagination",
    "PaginationRule",
    "SnapshotBundle",
    "SnapshotDoc",
    "SourceSpec",
    "SpecAuthor",
    "UrlTemplatePagination",
    "validate_relative_snapshot_path",
]
