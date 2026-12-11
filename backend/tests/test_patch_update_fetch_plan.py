"""L1 tests for M4b Task 6: UpdateFetchPlanOp, domain guard (C1), and secret guard (C2)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from faren.records.models import FieldDef, RecordSchema
from faren.sources.models import (
    BrowserAction,
    ExtractorCode,
    FetchPlan,
    SourceSpec,
    UrlTemplatePagination,
)
from faren.sources.patch import (
    MAX_AGENT_PATCH_PAGES,
    PatchExtractorBlocksOp,
    PatchOperationError,
    SearchReplaceBlock,
    SourceSpecPatch,
    UpdateFetchPlanOp,
    apply_patch_operations,
    fetch_plan_changes_domain,
)


def _base_spec(
    *,
    seed_url: str = "https://grants.example.org/list",
    tier: str = "static_http",
    secret_header_refs: dict[str, str] | None = None,
) -> SourceSpec:
    return SourceSpec(
        version=1,
        fetch_plan=FetchPlan(
            seed_urls=[seed_url],
            tier=tier,  # type: ignore[arg-type]
            secret_header_refs=secret_header_refs or {},
        ),
        record_schema=RecordSchema(
            fields=[
                FieldDef(name="id", type="str", required=True),
                FieldDef(name="title", type="str", required=True),
            ]
        ),
        record_key=["id"],
        extractor=ExtractorCode(
            source='def extract(reader, log):\n    return [{"id": "1", "title": "old"}]\n'
        ),
    )


def test_update_fetch_plan_allows_same_host_tier_and_actions_update() -> None:
    spec = _base_spec()
    new_plan = FetchPlan(
        seed_urls=["https://grants.example.org/api/v2/list"],
        tier="browser",
        actions=[BrowserAction(action="wait_for", selector="#list li")],
        max_pages=2,
    )
    assert fetch_plan_changes_domain(spec.fetch_plan, new_plan) is False

    patch = SourceSpecPatch(
        summary="Upgrade to browser tier and wait for dynamic list",
        operations=[
            UpdateFetchPlanOp(fetch_plan=new_plan),
            PatchExtractorBlocksOp(blocks=[SearchReplaceBlock(search='"old"', replace='"new"')]),
        ],
    )
    updated = apply_patch_operations(spec, patch, author="repair")
    assert updated.version == 2
    assert updated.fetch_plan == new_plan
    assert isinstance(updated.extractor, ExtractorCode)
    assert '"new"' in updated.extractor.source
    # Original spec stays untouched (copy-on-write).
    assert spec.fetch_plan.tier == "static_http"


def test_update_fetch_plan_rejects_any_patch_on_secret_header_source() -> None:
    secret_spec = _base_spec(secret_header_refs={"Authorization": "portal_cookie"})
    same_host_plan = FetchPlan(
        seed_urls=["https://grants.example.org/admin/export"],
        tier="static_http",
        secret_header_refs={"Authorization": "portal_cookie"},
    )
    patch = SourceSpecPatch(
        summary="Pivot path on secret source",
        operations=[UpdateFetchPlanOp(fetch_plan=same_host_plan)],
    )
    with pytest.raises(PatchOperationError, match="secret_header_refs"):
        apply_patch_operations(secret_spec, patch, author="repair")

    with pytest.raises(PatchOperationError, match="secret_header_refs"):
        apply_patch_operations(secret_spec, patch, author="explore")

    # Manual owner edit is still permitted.
    manual_updated = apply_patch_operations(secret_spec, patch, author="manual")
    assert manual_updated.fetch_plan == same_host_plan

    # Adding secret_header_refs onto a non-secret source via repair is also blocked.
    plain_spec = _base_spec()
    add_secret_patch = SourceSpecPatch(
        summary="Inject secret ref",
        operations=[UpdateFetchPlanOp(fetch_plan=same_host_plan)],
    )
    with pytest.raises(PatchOperationError, match="secret_header_refs"):
        apply_patch_operations(plain_spec, add_secret_patch, author="repair")


def test_update_fetch_plan_rejects_domain_change_and_cross_domain_pagination_unless_approved() -> (
    None
):
    spec = _base_spec(seed_url="https://grants.example.org/list")

    cross_host_plan = FetchPlan(
        seed_urls=["https://api.example.org/list"],
        tier="static_http",
    )
    assert fetch_plan_changes_domain(spec.fetch_plan, cross_host_plan) is True

    patch = SourceSpecPatch(
        summary="Switch to subdomain API",
        operations=[UpdateFetchPlanOp(fetch_plan=cross_host_plan)],
    )
    with pytest.raises(PatchOperationError, match="domain"):
        apply_patch_operations(spec, patch, author="repair", allow_domain_change=False)

    # Cross-domain pagination template on same-host seed_url must also be rejected!
    cross_pagination_plan = FetchPlan(
        seed_urls=["https://grants.example.org/list"],
        tier="static_http",
        pagination=UrlTemplatePagination(
            template="https://evil.example.net/p/{page}",
            start_page=1,
            end_page=2,
        ),
        max_pages=2,
    )
    assert fetch_plan_changes_domain(spec.fetch_plan, cross_pagination_plan) is True
    with pytest.raises(PatchOperationError, match="domain"):
        apply_patch_operations(
            spec,
            SourceSpecPatch(
                summary="Cross-host pagination",
                operations=[UpdateFetchPlanOp(fetch_plan=cross_pagination_plan)],
            ),
            author="repair",
        )

    # Explicitly approved user flow allows domain change.
    approved = apply_patch_operations(spec, patch, author="explore", allow_domain_change=True)
    assert approved.fetch_plan.seed_urls == ["https://api.example.org/list"]

    # Non-default port pivoting on loopback/same-host is blocked; http->https default port is OK.
    loopback_spec = _base_spec(seed_url="http://127.0.0.1:18080/list")
    other_port_plan = FetchPlan(seed_urls=["http://127.0.0.1:19999/trap"], tier="static_http")
    assert fetch_plan_changes_domain(loopback_spec.fetch_plan, other_port_plan) is True
    with pytest.raises(PatchOperationError, match="domain"):
        apply_patch_operations(
            loopback_spec,
            SourceSpecPatch(
                summary="Pivot loopback port",
                operations=[UpdateFetchPlanOp(fetch_plan=other_port_plan)],
            ),
            author="repair",
        )
    http_spec = _base_spec(seed_url="http://grants.example.org/list")
    https_plan = FetchPlan(seed_urls=["https://grants.example.org/list"], tier="static_http")
    assert fetch_plan_changes_domain(http_spec.fetch_plan, https_plan) is False


def test_update_fetch_plan_rejects_duplicate_ops_and_clamps_limits() -> None:
    spec = _base_spec()
    plan_a = FetchPlan(seed_urls=["https://grants.example.org/a"], tier="static_http")
    plan_b = FetchPlan(seed_urls=["https://grants.example.org/b"], tier="browser")

    with pytest.raises(ValidationError, match="update_fetch_plan"):
        SourceSpecPatch(
            summary="Duplicate fetch plan ops",
            operations=[
                UpdateFetchPlanOp(fetch_plan=plan_a),
                UpdateFetchPlanOp(fetch_plan=plan_b),
            ],
        )

    excess_pages_plan = FetchPlan(
        seed_urls=["https://grants.example.org/list"],
        tier="static_http",
        max_pages=MAX_AGENT_PATCH_PAGES + 1,
    )
    with pytest.raises(PatchOperationError, match="max_pages"):
        apply_patch_operations(
            spec,
            SourceSpecPatch(
                summary="Too many pages",
                operations=[UpdateFetchPlanOp(fetch_plan=excess_pages_plan)],
            ),
            author="repair",
        )
