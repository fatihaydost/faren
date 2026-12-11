"""Regression tests for M5 Task T1 pre-hardenings (C1, C2, I2, I3, m4, W1)."""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from faren.agent.health_canary import HealthCanary, HealthCanaryVerdict
from faren.llm.fake import FakeLLM
from faren.llm.model_config import (
    DEFAULT_OPENROUTER_BASE_URL,
    FAREN_ALLOW_PAID_MODELS_ENV,
    FAREN_SECRETS_PATH_ENV,
    ModelConfigRepository,
    ModelConfigRow,
    PaidModelNotAllowedError,
    assert_target_billing_allowed,
    is_openrouter_host,
    load_openrouter_api_key,
    validate_target_base_url_security,
)
from faren.llm.models import AttemptRecord, ModelTarget, RouterConfig, RouterResult
from faren.llm.router import LLMRouter, RawLLMOutcome
from faren.records.models import Expectations, FieldDef, RecordSchema
from faren.sandbox.base import SnapshotReader
from faren.sources.models import (
    FetchPlan,
    SnapshotBundle,
    SnapshotDoc,
    UrlTemplatePagination,
)
from faren.sources.patch import fetch_plan_changes_domain, url_changes_domain
from faren.storage.db import Database

T0 = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
_SCHEMA = RecordSchema(
    fields=[
        FieldDef(name="id", type="str", required=True),
        FieldDef(name="title", type="str", required=True),
    ]
)


class _SingleVerdictLLM:
    def __init__(self, verdict: HealthCanaryVerdict) -> None:
        self._verdict = verdict

    async def complete_structured(
        self,
        *,
        role: str,
        messages: list[dict[str, Any]],
        response_model: type[BaseModel],
        budget_key: str,
        **kwargs: Any,
    ) -> RouterResult[Any]:
        del role, messages, response_model, budget_key, kwargs
        return RouterResult(
            parsed=self._verdict,
            role="canary",
            budget_key="src_hc",
            target_name="fake-canary",
            provider="fake",
            model="fake/canary:free",
            attempts=[
                AttemptRecord(
                    role="canary",
                    budget_key="src_hc",
                    target_name="fake-canary",
                    provider="fake",
                    model="fake/canary:free",
                    attempt_number=1,
                    status="ok",
                    prompt_tokens=100,
                    completion_tokens=40,
                    total_tokens=140,
                    latency_ms=10.0,
                )
            ],
            total_tokens=140,
            prompt_tokens=100,
            completion_tokens=40,
        )


def _make_reader(html_bytes: bytes, *, source_id: str = "src_hc") -> SnapshotReader:
    doc = SnapshotDoc(
        url="https://grants.example.org/list",
        content_type="text/html; charset=utf-8",
        status_code=200,
        sha256=hashlib.sha256(html_bytes).hexdigest(),
        raw_bytes_path="doc_000.bin",
    )
    bundle = SnapshotBundle(
        bundle_id="bnd_hc_1",
        source_id=source_id,
        fetched_at=T0,
        documents=[doc],
    )
    return SnapshotReader.from_mapping(bundle, {"doc_000.bin": html_bytes})


async def test_health_canary_requires_js_rejects_short_empty_static_page_with_script(
    tmp_path: Path,
) -> None:
    """M5 I2 / m1: Short empty static page with analytics <script> must NOT false-trigger drift."""
    db = Database(tmp_path / "hc_m1.db")
    await db.initialize()
    try:
        # 1. Genuinely empty static page WITH analytics <script> tag -> empty_ok!
        empty_with_script = (
            b"<html><head><script src='/analytics.js'></script></head>"
            b"<body><main><h1>Burs Duyurulari</h1>"
            b"<p>Aktif ba\xc5\x9fvuru yok.</p></main></body></html>"
        )
        llm = _SingleVerdictLLM(
            HealthCanaryVerdict(
                items_present=False,
                estimated_item_count=0,
                sample_evidence=[],
                reason="Model mistakenly suspected JS",
                requires_javascript=True,
            )
        )
        hc = HealthCanary(llm, db, now=lambda: T0)
        res_empty = await hc.evaluate(
            source_id="src_empty",
            spec_version=1,
            reader=_make_reader(empty_with_script, source_id="src_empty"),
            schema=_SCHEMA,
            expectations=Expectations(min_records=1),
            extracted_count=0,
            fetch_tier="static_http",
        )
        assert res_empty.outcome == "empty_ok"

        # 2. Real unrendered SPA shell (<section id="spa-root"> + <script>) -> confirmed_drift!
        spa_shell = (
            b"<html><body><main><section id='spa-root' data-api='/api/items'>"
            b"<p>Loading announcements (JavaScript required)...</p></section>"
            b"<script>fetch('/api/items')</script></main></body></html>"
        )
        res_spa = await hc.evaluate(
            source_id="src_spa",
            spec_version=1,
            reader=_make_reader(spa_shell, source_id="src_spa"),
            schema=_SCHEMA,
            expectations=Expectations(min_records=1),
            extracted_count=0,
            fetch_tier="static_http",
        )
        assert res_spa.outcome == "confirmed_drift"

        # 3. Already fetch_tier="browser" -> requires_javascript suppressed -> empty_ok!
        res_already_browser = await hc.evaluate(
            source_id="src_browser",
            spec_version=1,
            reader=_make_reader(spa_shell, source_id="src_browser"),
            schema=_SCHEMA,
            expectations=Expectations(min_records=1),
            extracted_count=0,
            fetch_tier="browser",
        )
        assert res_already_browser.outcome == "empty_ok"
    finally:
        await db.close()


def test_domain_guard_rejects_https_downgrade_port_change_and_template_host_placeholder() -> None:
    """M5 I3 / m2: Reject https->http downgrades, port changes, and {page} inside authority."""
    # https -> http downgrade rejected on default & explicit ports
    assert url_changes_domain("https://example.org/a", "http://example.org/a") is True
    assert url_changes_domain("https://example.org:8443/a", "http://example.org:8443/a") is True

    # http -> https upgrade on same default port permitted; port change still rejected
    assert url_changes_domain("http://example.org/a", "https://example.org/a") is False
    assert url_changes_domain("http://example.org:8080/a", "https://example.org:443/a") is True

    # IDNA normalization parity
    assert (
        url_changes_domain("https://b\u00fccher.example/a", "https://xn--bcher-kva.example/b")
        is False
    )

    # fetch_plan_changes_domain enforces downgrade guard
    old_https = FetchPlan(seed_urls=["https://grants.example.org/list"])
    new_http = FetchPlan(seed_urls=["http://grants.example.org/list"])
    assert fetch_plan_changes_domain(old_https, new_http) is True

    # UrlTemplatePagination forbids {page}, '@', and '\' in scheme/authority
    for bad_template in (
        "https://p{page}.example.org/items",
        "https://example.org:80{page}/items",
        "http{page}://example.org/items",
        "https://user@example.org/items?p={page}",
        "https://example.org\\evil.com/items?p={page}",
    ):
        with pytest.raises(ValidationError):
            UrlTemplatePagination(template=bad_template)

    # Valid path/query templates pass
    ok_pag = UrlTemplatePagination(template="https://example.org/items?page={page}")
    assert ok_pag.template.endswith("{page}")


def test_fetch_plan_rejects_forbidden_secret_headers() -> None:
    """M5 C2: FetchPlan blocks Host, framing, hop-by-hop, and Proxy-* secret headers."""
    for forbidden in (
        "Host",
        "Content-Length",
        "Transfer-Encoding",
        "Connection",
        "Keep-Alive",
        "TE",
        "Trailer",
        "Upgrade",
        "Expect",
        "Proxy-Authorization",
        "proxy-connection",
    ):
        with pytest.raises(ValidationError):
            FetchPlan(
                seed_urls=["https://example.org/private"],
                secret_header_refs={forbidden: "my_secret"},
            )

    # Normal auth/cookie headers allowed on static_http
    ok_plan = FetchPlan(
        seed_urls=["https://example.org/private"],
        secret_header_refs={"Authorization": "api_tok", "Cookie": "sess_cookie"},
    )
    assert ok_plan.secret_header_refs["Authorization"] == "api_tok"


def test_model_config_base_url_security_and_replace_role_targets(tmp_path: Path) -> None:
    """M5 C1 / r3: Unconditional base_url SSRF/exfiltration guard and atomic role replacement."""
    assert is_openrouter_host("https://openrouter.ai/api/v1") is True
    assert is_openrouter_host("https://openrouter.ai:443/api/v1") is True
    assert is_openrouter_host("https://user@openrouter.ai/api/v1") is False
    assert is_openrouter_host("https://openrouter.ai:8443/api/v1") is False

    # OpenRouter pointing elsewhere MUST fail EVEN when FAREN_ALLOW_PAID_MODELS=1!
    evil_or = ModelTarget(
        name="evil-or",
        provider="openrouter",
        model="openai/gpt-4o",
        base_url="https://attacker.example/v1",
    )
    with pytest.raises(PaidModelNotAllowedError):
        assert_target_billing_allowed(evil_or, env={FAREN_ALLOW_PAID_MODELS_ENV: "1"})

    # openai_compat self-bind-port SSRF blocked
    self_ssrf = ModelTarget(
        name="self-loop",
        provider="openai_compat",
        model="local-model",
        base_url="http://127.0.0.1:8000/v1",
    )
    with pytest.raises(PaidModelNotAllowedError):
        validate_target_base_url_security(self_ssrf, self_bind_port=8000)

    # openai_compat metadata IP & plaintext remote blocked even with FAREN_ALLOW_PAID_MODELS=1
    for bad_url in (
        "https://169.254.169.254/latest/meta-data",
        "http://api.example.com/v1",
        "https://user:pass@api.example.com/v1",
    ):
        bad_compat = ModelTarget(
            name="bad-compat",
            provider="openai_compat",
            model="gpt-4o",
            base_url=bad_url,
        )
        with pytest.raises(PaidModelNotAllowedError):
            assert_target_billing_allowed(bad_compat, env={FAREN_ALLOW_PAID_MODELS_ENV: "1"})


async def test_model_config_replace_role_targets_and_router_update_config(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """M5 C1 + m4: Atomic role replacement, LLMRouter.update_config, and missing env warning."""
    db = Database(tmp_path / "mc.db")
    await db.initialize()
    try:
        row_a = ModelConfigRow(
            role="analyst",
            priority=0,
            target_name="or-primary",
            provider="openrouter",
            model="meta/muse-ember-1.1:free",
            base_url=DEFAULT_OPENROUTER_BASE_URL,
            extra_body={"reasoning": {"effort": "low"}},
            updated_at=T0,
        )
        row_b = ModelConfigRow(
            role="analyst",
            priority=0,
            target_name="or-replacement",
            provider="openrouter",
            model="nvidia/nemotron-3.5-super-vl:free",
            base_url=DEFAULT_OPENROUTER_BASE_URL,
            extra_body={"reasoning": {"enabled": False}},
            updated_at=T0,
        )
        row_explorer = ModelConfigRow(
            role="explorer",
            priority=0,
            target_name="exp-primary",
            provider="openrouter",
            model="meta/muse-ember-1.1:free",
            base_url=DEFAULT_OPENROUTER_BASE_URL,
            updated_at=T0,
        )

        def _tx(conn: Any) -> tuple[list[ModelConfigRow], list[ModelConfigRow]]:
            ModelConfigRepository.replace_role_targets(conn, "analyst", [row_a])
            ModelConfigRepository.replace_role_targets(conn, "explorer", [row_explorer])
            ModelConfigRepository.replace_role_targets(conn, "analyst", [row_b])
            return (
                ModelConfigRepository.list_rows(conn, role="analyst", include_disabled=True),
                ModelConfigRepository.list_rows(conn, role="explorer", include_disabled=True),
            )

        analyst_rows, explorer_rows = await db.run(_tx)
        assert [r.target_name for r in analyst_rows] == ["or-replacement"]
        assert analyst_rows[0].extra_body == {"reasoning": {"enabled": False}}
        assert [r.target_name for r in explorer_rows] == ["exp-primary"]
    finally:
        await db.close()

    # LLMRouter.update_config swaps chains atomically and enforces B-R1
    class _Out(BaseModel):
        v: str

    t1 = ModelTarget(name="t1", provider="fake", model="fake-1")
    t2 = ModelTarget(name="t2", provider="fake", model="fake-2")
    fake = FakeLLM(
        responses={
            "t1": [RawLLMOutcome(text='{"v": "one"}', finish_reason="stop")],
            "t2": [RawLLMOutcome(text='{"v": "two"}', finish_reason="stop")],
        }
    )
    router = LLMRouter(RouterConfig(chains={"analyst": [t1]}), fake)
    res1 = await router.complete_structured(
        role="analyst",
        messages=[{"role": "user", "content": "hi"}],
        response_model=_Out,
        budget_key="src_1",
    )
    assert res1.parsed.v == "one"

    router.update_config(RouterConfig(chains={"analyst": [t2]}))
    res2 = await router.complete_structured(
        role="analyst",
        messages=[{"role": "user", "content": "hi"}],
        response_model=_Out,
        budget_key="src_1",
    )
    assert res2.parsed.v == "two"

    # Public+i18n m4: missing FAREN_SECRETS_PATH logs calm warning
    missing_file = tmp_path / "does-not-exist.env"
    with caplog.at_level(logging.WARNING, logger="faren.llm.model_config"):
        loaded = load_openrouter_api_key(env={FAREN_SECRETS_PATH_ENV: str(missing_file)})
    assert loaded is None
    assert str(missing_file) in caplog.text
