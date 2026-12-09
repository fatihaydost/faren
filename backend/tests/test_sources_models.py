"""Tests for Core Contracts Group 2: FetchPlan, SnapshotBundle, and SourceSpec."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from faren.records.models import Expectations, FieldDef, RecordSchema
from faren.sources import models as sources_models
from faren.sources.models import (
    BrowserAction,
    CapturedXHR,
    FetchPlan,
    FetchTier,
    Learning,
    LearningCategory,
    NextLinkPagination,
    PaginationRule,
    SnapshotBundle,
    SnapshotDoc,
    SourceSpec,
    SpecAuthor,
    UrlTemplatePagination,
)

VALID_SHA256 = "a" * 64
VALID_SHA256_UPPER = "0123456789ABCDEF" * 4


def _sample_schema() -> RecordSchema:
    return RecordSchema(
        fields=[
            FieldDef(name="org", type="str", required=True),
            FieldDef(name="slug", type="str", required=True),
            FieldDef(name="title", type="str", required=True),
            FieldDef(name="url", type="url", required=True),
            FieldDef(name="note", type="str", required=False),
        ]
    )


def _sample_fetch_plan() -> FetchPlan:
    return FetchPlan(
        seed_urls=["https://example.org/announcements"],
        tier="static_http",
        max_pages=5,
    )


def _sample_spec(**overrides: Any) -> SourceSpec:
    defaults: dict[str, Any] = {
        "version": 1,
        "fetch_plan": _sample_fetch_plan(),
        "record_schema": _sample_schema(),
        "record_key": ["org", "slug"],
        "expectations": Expectations(),
        "extractor_code": "def extract(bundle):\n    return []\n",
        "learnings": [],
        "author": "explore",
        "summary": "Initial announcement extractor",
    }
    defaults.update(overrides)
    return SourceSpec(**defaults)


def test_fetch_plan_rejects_non_http_seed_url_and_excessive_max_pages() -> None:
    # Valid defaults and boundary max_pages (1 and 50).
    plan_min = FetchPlan(
        seed_urls=["https://example.org/list", "http://example.org:8080/feed"],
        max_pages=1,
    )
    assert plan_min.tier == "static_http"
    assert plan_min.pagination is None
    assert plan_min.max_pages == 1
    assert plan_min.detail_link_selector is None
    assert plan_min.actions == []
    assert plan_min.secret_header_refs == {}

    plan_max = FetchPlan(
        seed_urls=["https://example.org/list"],
        tier="feed",
        max_pages=50,
        detail_link_selector="article a.detail",
    )
    assert plan_max.max_pages == 50
    assert plan_max.detail_link_selector == "article a.detail"

    # Non-http/https, relative, and malformed seed URLs are rejected.
    bad_urls = [
        "file:///etc/passwd",
        "ftp://example.org/list",
        "javascript:alert(1)",
        "data:text/html,<h1>hi</h1>",
        "/relative/path",
        "//example.org/scheme-relative",
        "",
        "   ",
        "https://",
        "https://example.org/a\n",
        " https://example.org/leading-space",
    ]
    for bad_url in bad_urls:
        with pytest.raises(ValidationError):
            FetchPlan(seed_urls=[bad_url])

    # Empty seed_urls list is rejected.
    with pytest.raises(ValidationError):
        FetchPlan(seed_urls=[])

    # max_pages must be bounded in 1..50 and must not be a bool.
    for bad_pages in (0, -1, 51, 100):
        with pytest.raises(ValidationError):
            FetchPlan(seed_urls=["https://example.org/list"], max_pages=bad_pages)

    with pytest.raises(ValidationError):
        FetchPlan.model_validate({"seed_urls": ["https://example.org/list"], "max_pages": True})

    # Blank detail_link_selector, invalid tier, and extra fields are rejected.
    with pytest.raises(ValidationError):
        FetchPlan(seed_urls=["https://example.org/list"], detail_link_selector="   ")

    with pytest.raises(ValidationError):
        FetchPlan.model_validate({"seed_urls": ["https://example.org/list"], "tier": "websocket"})

    with pytest.raises(ValidationError):
        FetchPlan.model_validate(
            {"seed_urls": ["https://example.org/list"], "unexpected_field": 123}
        )


def test_fetch_plan_validates_typed_pagination_rules() -> None:
    # Accepts NextLinkPagination (model and dict forms).
    next_link = NextLinkPagination(selector="a.pagination-next")
    plan_next = FetchPlan(
        seed_urls=["https://example.org/items"],
        pagination=next_link,
        max_pages=10,
    )
    assert isinstance(plan_next.pagination, NextLinkPagination)
    assert plan_next.pagination.kind == "next_link"
    assert plan_next.pagination.selector == "a.pagination-next"

    plan_next_dict = FetchPlan.model_validate(
        {
            "seed_urls": ["https://example.org/items"],
            "pagination": {"kind": "next_link", "selector": "nav a[rel='next']"},
        }
    )
    assert isinstance(plan_next_dict.pagination, NextLinkPagination)

    # Accepts UrlTemplatePagination (default start=1, end=5, equal bounds, and 0-based start).
    url_tpl = UrlTemplatePagination(template="https://example.org/items?page={page}")
    assert url_tpl.kind == "url_template"
    assert url_tpl.start_page == 1
    assert url_tpl.end_page == 5

    plan_tpl = FetchPlan(
        seed_urls=["https://example.org/items"],
        pagination=url_tpl,
        max_pages=5,
    )
    assert isinstance(plan_tpl.pagination, UrlTemplatePagination)

    single_page_tpl = UrlTemplatePagination(
        template="http://example.org/p/{page}",
        start_page=0,
        end_page=0,
    )
    assert single_page_tpl.start_page == 0
    assert single_page_tpl.end_page == 0

    # Rejects missing "{page}" placeholder.
    with pytest.raises(ValidationError, match=r"\{page\}"):
        UrlTemplatePagination(template="https://example.org/items?page=1")

    # Rejects non-http/https URL templates even when "{page}" is present.
    for bad_template in (
        "file:///etc/page/{page}",
        "/items?page={page}",
        "javascript:go({page})",
        "ftp://example.org/p/{page}",
        "https://example.org/p/{page}\n",
    ):
        with pytest.raises(ValidationError):
            UrlTemplatePagination(template=bad_template)

    # Rejects end_page < start_page, negative pages, and bool page numbers.
    with pytest.raises(ValidationError, match="end_page"):
        UrlTemplatePagination(
            template="https://example.org/items?page={page}",
            start_page=5,
            end_page=3,
        )

    with pytest.raises(ValidationError):
        UrlTemplatePagination(
            template="https://example.org/items?page={page}",
            start_page=-1,
            end_page=2,
        )

    with pytest.raises(ValidationError):
        UrlTemplatePagination.model_validate(
            {
                "kind": "url_template",
                "template": "https://example.org/items?page={page}",
                "start_page": True,
                "end_page": 5,
            }
        )

    # Rejects raw string pagination and unknown discriminator kinds (C4).
    with pytest.raises(ValidationError):
        FetchPlan.model_validate(
            {
                "seed_urls": ["https://example.org/items"],
                "pagination": "a.next",
            }
        )

    with pytest.raises(ValidationError):
        FetchPlan.model_validate(
            {
                "seed_urls": ["https://example.org/items"],
                "pagination": {"kind": "infinite_scroll", "selector": ".more"},
            }
        )

    # Rejects blank next-link selector and extra fields on pagination rules.
    with pytest.raises(ValidationError):
        NextLinkPagination(selector="   ")

    with pytest.raises(ValidationError):
        NextLinkPagination.model_validate(
            {"kind": "next_link", "selector": "a.next", "extra": True}
        )

    with pytest.raises(ValidationError):
        UrlTemplatePagination.model_validate(
            {
                "kind": "url_template",
                "template": "https://example.org/p/{page}",
                "extra": True,
            }
        )


def test_fetch_plan_rejects_secret_header_refs_on_browser_tier() -> None:
    # Tier 1 HTTP tiers allow secret_header_refs (spec §1.3 & ADR-001).
    for allowed_tier in ("static_http", "feed", "pdf"):
        plan = FetchPlan(
            seed_urls=["https://portal.example.org/protected"],
            tier=allowed_tier,
            secret_header_refs={"Authorization": "sec_portal_token", "Cookie": "sec_session"},
        )
        assert plan.secret_header_refs == {
            "Authorization": "sec_portal_token",
            "Cookie": "sec_session",
        }

    # Browser tier MUST reject non-empty secret_header_refs (v1 Tier 1 HTTP auth only).
    with pytest.raises(ValidationError, match="browser"):
        FetchPlan(
            seed_urls=["https://portal.example.org/app"],
            tier="browser",
            secret_header_refs={"Authorization": "sec_portal_token"},
        )

    # Browser tier with empty secret_header_refs and valid declarative BrowserActions passes.
    browser_plan = FetchPlan(
        seed_urls=["https://spa.example.org/list"],
        tier="browser",
        actions=[
            BrowserAction(action="wait_for", selector=".cards", timeout_ms=8000),
            BrowserAction(action="fill", selector="input#search", value="scholarship"),
            BrowserAction(action="click", selector="button.apply"),
            BrowserAction(action="scroll"),
        ],
    )
    assert browser_plan.tier == "browser"
    assert len(browser_plan.actions) == 4
    assert browser_plan.secret_header_refs == {}

    # Reject invalid HTTP header names, case-insensitive duplicates, and blank secret refs.
    for bad_headers in (
        {"": "sec_a"},
        {"Bad Header": "sec_a"},
        {"X-Inject\r\nEvil": "sec_a"},
        {"Host: evil": "sec_a"},
        {"Authorization": ""},
        {"Authorization": "   "},
        {"Authorization": "sec a"},
        {"Authorization": "sec_a", "authorization": "sec_b"},
    ):
        with pytest.raises(ValidationError):
            FetchPlan(
                seed_urls=["https://example.org/private"],
                tier="static_http",
                secret_header_refs=bad_headers,
            )

    # BrowserAction enforces valid action requirements, timeout bounds, and extra="forbid".
    with pytest.raises(ValidationError):
        BrowserAction(action="click")  # missing selector
    with pytest.raises(ValidationError):
        BrowserAction(action="fill", selector="input#q")  # missing value
    with pytest.raises(ValidationError):
        BrowserAction(action="wait_for", selector="   ")
    with pytest.raises(ValidationError):
        BrowserAction(action="scroll", timeout_ms=0)
    with pytest.raises(ValidationError):
        BrowserAction.model_validate({"action": "scroll", "timeout_ms": True})
    with pytest.raises(ValidationError):
        BrowserAction.model_validate({"action": "hover", "selector": ".item"})
    with pytest.raises(ValidationError):
        BrowserAction.model_validate({"action": "scroll", "extra": 1})


def test_snapshot_bundle_requires_non_empty_documents_and_round_trips() -> None:
    fetched_at = datetime(2026, 12, 9, 15, 30, 0, tzinfo=UTC)
    xhr = CapturedXHR(
        url="https://example.org/api/items?page=1",
        method="GET",
        status_code=200,
        content_type="application/json; charset=utf-8",
        body_sha256=VALID_SHA256_UPPER,
        raw_bytes_path="xhr/0.json",
    )
    doc = SnapshotDoc(
        url="https://example.org/items",
        content_type="text/html; charset=utf-8",
        status_code=200,
        sha256=VALID_SHA256,
        raw_bytes_path="docs/0.html",
        captured_xhr=[xhr],
    )
    bundle = SnapshotBundle(
        bundle_id="bnd_01JXYZ",
        source_id="src_01JABC",
        fetched_at=fetched_at,
        documents=[doc],
    )

    reloaded = SnapshotBundle.model_validate_json(bundle.model_dump_json())
    assert reloaded == bundle

    # Empty documents list is rejected.
    with pytest.raises(ValidationError):
        SnapshotBundle(
            bundle_id="bnd_empty",
            source_id="src_01JABC",
            fetched_at=fetched_at,
            documents=[],
        )

    # Invalid sha256 / body_sha256 values (wrong length, non-hex, trailing newline) are rejected.
    for bad_hash in ("a" * 63, "a" * 65, "g" * 64, "0x" + "a" * 62, VALID_SHA256 + "\n", ""):
        with pytest.raises(ValidationError):
            SnapshotDoc(
                url="https://example.org/items",
                content_type="text/html",
                status_code=200,
                sha256=bad_hash,
                raw_bytes_path="docs/0.html",
            )
        with pytest.raises(ValidationError):
            CapturedXHR(
                url="https://example.org/api/items",
                method="GET",
                status_code=200,
                content_type="application/json",
                body_sha256=bad_hash,
                raw_bytes_path="xhr/0.json",
            )

    # Non-http URLs on SnapshotDoc and CapturedXHR are rejected.
    for bad_url in ("file:///etc/passwd", "/items", "javascript:alert(1)"):
        with pytest.raises(ValidationError):
            SnapshotDoc(
                url=bad_url,
                content_type="text/html",
                status_code=200,
                sha256=VALID_SHA256,
                raw_bytes_path="docs/0.html",
            )
        with pytest.raises(ValidationError):
            CapturedXHR(
                url=bad_url,
                method="POST",
                status_code=200,
                content_type="application/json",
                body_sha256=VALID_SHA256,
                raw_bytes_path="xhr/0.json",
            )

    # Invalid status_code, blank identifiers/paths, bad HTTP method, and extra fields are rejected.
    for bad_status in (99, 600, -200):
        with pytest.raises(ValidationError):
            SnapshotDoc(
                url="https://example.org/items",
                content_type="text/html",
                status_code=bad_status,
                sha256=VALID_SHA256,
                raw_bytes_path="docs/0.html",
            )
    with pytest.raises(ValidationError):
        SnapshotDoc.model_validate(
            {
                "url": "https://example.org/items",
                "content_type": "text/html",
                "status_code": True,
                "sha256": VALID_SHA256,
                "raw_bytes_path": "docs/0.html",
            }
        )
    with pytest.raises(ValidationError):
        CapturedXHR(
            url="https://example.org/api",
            method="GET /bad",
            status_code=200,
            content_type="application/json",
            body_sha256=VALID_SHA256,
            raw_bytes_path="xhr/0.json",
        )
    with pytest.raises(ValidationError):
        SnapshotBundle(
            bundle_id="   ",
            source_id="src_1",
            fetched_at=fetched_at,
            documents=[doc],
        )
    with pytest.raises(ValidationError):
        SnapshotDoc(
            url="https://example.org/items",
            content_type="text/html",
            status_code=200,
            sha256=VALID_SHA256,
            raw_bytes_path="docs/0.html\x00evil",
        )
    with pytest.raises(ValidationError):
        SnapshotBundle.model_validate(
            {
                "bundle_id": "bnd_1",
                "source_id": "src_1",
                "fetched_at": fetched_at,
                "documents": [doc.model_dump()],
                "extra": True,
            }
        )


def test_source_spec_enforces_record_key_is_required_schema_field_list() -> None:
    # Accepts single required field and composite required fields.
    spec_single = _sample_spec(record_key=["org"])
    assert spec_single.record_key == ["org"]

    spec_composite = _sample_spec(record_key=["org", "slug"])
    assert spec_composite.record_key == ["org", "slug"]

    # Rejects empty record_key.
    with pytest.raises(ValidationError):
        _sample_spec(record_key=[])

    # Rejects key field missing from RecordSchema.
    with pytest.raises(ValidationError, match="missing_field"):
        _sample_spec(record_key=["missing_field"])

    # Rejects optional schema field (required=False).
    with pytest.raises(ValidationError, match="required"):
        _sample_spec(record_key=["org", "note"])

    # Rejects duplicate key fields in record_key.
    with pytest.raises(ValidationError, match="duplicate"):
        _sample_spec(record_key=["org", "org"])

    # Rejects non-positive/bool version, blank extractor_code, invalid author, and extra fields.
    with pytest.raises(ValidationError):
        _sample_spec(version=0)
    with pytest.raises(ValidationError):
        SourceSpec.model_validate({**_sample_spec().model_dump(), "version": True})
    with pytest.raises(ValidationError):
        _sample_spec(extractor_code="   \n\t  ")
    with pytest.raises(ValidationError):
        _sample_spec(author="bot")
    with pytest.raises(ValidationError):
        SourceSpec.model_validate({**_sample_spec().model_dump(), "extra_key": "nope"})


def test_source_spec_caps_active_learnings_at_20_and_summary_at_500() -> None:
    active_20 = [
        Learning(id=f"active-{i}", note=f"DOM note {i}", category="dom", active=True)
        for i in range(20)
    ]
    retired_5 = [
        Learning(
            id=f"retired-{i}",
            note=f"Old quirk {i}",
            category="quirk",
            active=False,
            retired_reason="Site redesign removed old banner",
        )
        for i in range(5)
    ]

    # 20 active + 5 retired learnings and exact 500-char summary are accepted.
    spec = _sample_spec(
        learnings=[*active_20, *retired_5],
        summary="x" * 500,
    )
    assert sum(1 for item in spec.learnings if item.active) == 20
    assert len(spec.learnings) == 25
    assert len(spec.summary) == 500

    # 21 active learnings are rejected (ADR-002).
    active_21 = [
        *active_20,
        Learning(id="active-20", note="One too many", category="parsing", active=True),
    ]
    with pytest.raises(ValidationError, match="20"):
        _sample_spec(learnings=active_21)

    # Duplicate learning IDs (even active + retired) are rejected.
    with pytest.raises(ValidationError, match="Duplicate learning"):
        _sample_spec(
            learnings=[
                Learning(id="dup-1", note="Active note", category="dom", active=True),
                Learning(
                    id="dup-1",
                    note="Retired note",
                    category="dom",
                    active=False,
                    retired_reason="Replaced",
                ),
            ]
        )

    # 501-char summary is rejected (ADR-002).
    with pytest.raises(ValidationError):
        _sample_spec(summary="x" * 501)

    # Learning enforces coherent active/retired_reason, blank checks, and extra="forbid".
    with pytest.raises(ValidationError, match="retired_reason"):
        Learning(id="l-1", note="Still active", active=True, retired_reason="Contradictory")
    with pytest.raises(ValidationError):
        Learning(id="l-2", note="   ")
    with pytest.raises(ValidationError):
        Learning(id="   ", note="Valid note")
    with pytest.raises(ValidationError):
        Learning(id="l-3", note="Retired", active=False, retired_reason="   ")
    with pytest.raises(ValidationError):
        Learning.model_validate({"id": "l-4", "note": "Note", "extra": 1})


def test_source_spec_json_round_trip() -> None:
    # Verify expected public type aliases / symbols are exported cleanly from faren.sources.models.
    expected_exports = {
        "LearningCategory",
        "SpecAuthor",
        "FetchTier",
        "BrowserAction",
        "NextLinkPagination",
        "UrlTemplatePagination",
        "PaginationRule",
        "FetchPlan",
        "CapturedXHR",
        "SnapshotDoc",
        "SnapshotBundle",
        "Learning",
        "SourceSpec",
    }
    assert expected_exports.issubset(set(sources_models.__all__))
    _type_refs: tuple[object, ...] = (FetchTier, LearningCategory, SpecAuthor, PaginationRule)
    assert len(_type_refs) == 4

    # Round-trip 1: Tier 1 HTTP with UrlTemplatePagination, secret_header_refs, and learnings.
    http_spec = SourceSpec(
        version=3,
        fetch_plan=FetchPlan(
            seed_urls=["https://example.org/scholarships"],
            tier="static_http",
            pagination=UrlTemplatePagination(
                template="https://example.org/scholarships?page={page}",
                start_page=1,
                end_page=4,
            ),
            max_pages=4,
            detail_link_selector="article.item a.more",
            secret_header_refs={"Authorization": "sec_api_key"},
        ),
        record_schema=_sample_schema(),
        record_key=["org", "slug"],
        expectations=Expectations(
            min_records=2,
            can_be_empty=False,
            max_drop_ratio=0.5,
            max_churn_ratio=0.6,
            min_key_overlap=0.7,
            min_fill_rate=0.85,
            sample_records=[
                {
                    "org": "KBU",
                    "slug": "merit-2026",
                    "title": "Merit Scholarship",
                    "url": "https://example.org/scholarships/merit-2026",
                }
            ],
        ),
        extractor_code="def extract(bundle):\n    return []\n",
        learnings=[
            Learning(id="l-1", note="Dates use DD.MM.YYYY", category="parsing", active=True),
            Learning(
                id="l-0",
                note="Old table layout",
                category="dom",
                active=False,
                retired_reason="Migrated to card layout in v3",
            ),
        ],
        author="repair",
        summary="Adapted selectors for v3 card grid layout",
    )

    http_reloaded = SourceSpec.model_validate_json(http_spec.model_dump_json())
    assert http_reloaded == http_spec
    assert isinstance(http_reloaded.fetch_plan.pagination, UrlTemplatePagination)

    # Round-trip 2: Tier 3 browser with NextLinkPagination and declarative BrowserActions.
    browser_spec = SourceSpec(
        version=2,
        fetch_plan=FetchPlan(
            seed_urls=["https://spa.example.org/catalog"],
            tier="browser",
            pagination=NextLinkPagination(selector="button.next-page"),
            max_pages=10,
            actions=[
                BrowserAction(action="wait_for", selector=".product-grid", timeout_ms=10_000),
                BrowserAction(action="scroll"),
            ],
        ),
        record_schema=_sample_schema(),
        record_key=["org", "slug"],
        expectations=Expectations(),
        extractor_code="def extract(bundle):\n    return []\n",
        learnings=[],
        author="manual",
        summary="Switched to browser tier for client-side catalog rendering",
    )

    browser_reloaded = SourceSpec.model_validate_json(browser_spec.model_dump_json())
    assert browser_reloaded == browser_spec
    assert isinstance(browser_reloaded.fetch_plan.pagination, NextLinkPagination)
