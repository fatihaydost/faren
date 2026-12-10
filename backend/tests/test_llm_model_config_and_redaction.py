"""Tests for ModelConfigRepository, default :free chains, B-R1 guard, and .env loader."""

from __future__ import annotations

import logging
import os
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError

from faren.errors import ModelCorrectableError
from faren.llm.budget_store import SqliteTokenBudgetStore
from faren.llm.fake import FakeLLM
from faren.llm.model_config import (
    DEFAULT_OPENROUTER_BASE_URL,
    DEFAULT_SECRETS_ENV_PATH,
    FAREN_ALLOW_PAID_MODELS_ENV,
    OPENROUTER_API_KEY_ENV,
    ModelConfigRepository,
    ModelConfigRow,
    PaidModelNotAllowedError,
    assert_target_billing_allowed,
    default_free_router_config,
    is_loopback_base_url,
    is_openrouter_host,
    load_openrouter_api_key,
)
from faren.llm.models import LLMRouterError, ModelTarget, ProviderKind, RouterConfig
from faren.llm.openai_transport import OpenAICompatTransport
from faren.llm.rate_limit import KeyedRpmLimiter
from faren.llm.router import LLMRouter, RawLLMOutcome
from faren.storage.db import Database
from tests.support.llm_stub_server import FaultInjectionLLMStub


class _Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str


def _ok_outcome(answer: str = "ok") -> RawLLMOutcome:
    return RawLLMOutcome(
        text=f'{{"answer": "{answer}"}}',
        finish_reason="stop",
        prompt_tokens=20,
        completion_tokens=10,
        total_tokens=30,
    )


async def test_paid_model_guard_rejects_remote_non_free_and_bypasses_at_load_and_invoke_time() -> (
    None
):
    """B-R1 & R7d: guard rejects remote paid slugs, B-R1a/B-R1b bypasses, and post-init mutation."""
    assert issubclass(PaidModelNotAllowedError, LLMRouterError)

    rejected_targets: list[tuple[str, ModelTarget]] = [
        (
            "openrouter-paid-slug",
            ModelTarget(
                name="or-paid",
                provider="openrouter",
                model="openai/gpt-4o",
                base_url=DEFAULT_OPENROUTER_BASE_URL,
            ),
        ),
        (
            "openrouter-auto-router",
            ModelTarget(
                name="or-auto",
                provider="openrouter",
                model="openrouter/auto",
            ),
        ),
        (
            "openrouter-bare-free-suffix",
            ModelTarget(
                name="or-bare-free",
                provider="openrouter",
                model=":free",
            ),
        ),
        (
            "remote-openai-compat-with-free-suffix-b-r1a",
            ModelTarget(
                name="remote-compat-free",
                provider="openai_compat",
                model="foo:free",
                base_url="https://api.example.com/v1",
            ),
        ),
        (
            "remote-openai-compat-default-none-base-url",
            ModelTarget(
                name="remote-compat-none",
                provider="openai_compat",
                model="gpt-4o:free",
                base_url=None,
            ),
        ),
        (
            "openrouter-extra-body-models-mixed-paid-b-r1b",
            ModelTarget(
                name="or-models-mixed",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"models": ["meta/muse-ember-1.1:free", "openai/gpt-4o"]},
            ),
        ),
        (
            "openrouter-extra-body-models-empty-list",
            ModelTarget(
                name="or-models-empty",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"models": []},
            ),
        ),
        (
            "openrouter-extra-body-models-non-list",
            ModelTarget(
                name="or-models-str",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"models": "meta/muse-ember-1.1:free"},
            ),
        ),
        (
            "openrouter-extra-body-models-non-str-item",
            ModelTarget(
                name="or-models-int",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"models": [123]},
            ),
        ),
        (
            "openrouter-extra-body-route-override",
            ModelTarget(
                name="or-route",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"route": "fallback"},
            ),
        ),
        (
            "openrouter-extra-body-route-uppercase",
            ModelTarget(
                name="or-route-upper",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"ROUTE": "fallback"},
            ),
        ),
        (
            "openrouter-extra-body-model-override",
            ModelTarget(
                name="or-extra-model",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"model": "openai/gpt-4o"},
            ),
        ),
        (
            "openrouter-extra-body-model-uppercase",
            ModelTarget(
                name="or-extra-model-upper",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"MODEL": "openai/gpt-4o"},
            ),
        ),
        (
            "openrouter-extra-body-model-even-free",
            ModelTarget(
                name="or-extra-model-free",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                extra_body={"model": "meta/muse-ember-1.1:free"},
            ),
        ),
        (
            "openrouter-non-openrouter-proxy-host",
            ModelTarget(
                name="or-proxy",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                base_url="https://proxy.example.com/v1",
            ),
        ),
        (
            "openrouter-subdomain-spoof",
            ModelTarget(
                name="or-subdomain",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                base_url="https://evil.openrouter.ai/api/v1",
            ),
        ),
        (
            "openrouter-suffix-spoof",
            ModelTarget(
                name="or-suffix-spoof",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                base_url="https://openrouter.ai.evil.com/api/v1",
            ),
        ),
        (
            "openrouter-loopback-host-rejected",
            ModelTarget(
                name="or-loopback",
                provider="openrouter",
                model="meta/muse-ember-1.1:free",
                base_url="http://127.0.0.1:11434/v1",
            ),
        ),
    ]

    for label, bad_target in rejected_targets:
        with pytest.raises(PaidModelNotAllowedError, match=r".+"):
            assert_target_billing_allowed(bad_target, env={})

        spy = FakeLLM(responses={bad_target.name: [_ok_outcome()]})
        with pytest.raises(PaidModelNotAllowedError):
            LLMRouter(RouterConfig(chains={"explorer": [bad_target]}), spy, env={})
        assert spy.invocations == [], f"Zero invocations expected on init rejection for {label}"

    def _mutate_to_remote_compat(target: ModelTarget) -> None:
        target.provider = "openai_compat"
        target.base_url = "https://api.example.com/v1"

    def _mutate_model_paid(target: ModelTarget) -> None:
        target.model = "openai/gpt-4o"

    def _mutate_extra_body_route(target: ModelTarget) -> None:
        target.extra_body["route"] = "fallback"

    def _mutate_extra_body_model(target: ModelTarget) -> None:
        target.extra_body["model"] = "openai/gpt-4o"

    def _mutate_extra_body_model_upper(target: ModelTarget) -> None:
        target.extra_body["MODEL"] = "openai/gpt-4o"

    def _mutate_extra_body_models(target: ModelTarget) -> None:
        target.extra_body["models"] = ["meta/muse-ember-1.1:free", "openai/gpt-4o"]

    def _mutate_base_url_proxy(target: ModelTarget) -> None:
        target.base_url = "https://proxy.example.com/v1"

    # Post-init mutation cases (R7d): valid at __init__, mutated before invoke -> 0 calls.
    mutation_cases: list[tuple[str, Callable[[ModelTarget], None]]] = [
        ("mutate-model-paid", _mutate_model_paid),
        ("mutate-extra-body-route", _mutate_extra_body_route),
        ("mutate-extra-body-model-paid", _mutate_extra_body_model),
        ("mutate-extra-body-model-upper", _mutate_extra_body_model_upper),
        ("mutate-extra-body-models-paid", _mutate_extra_body_models),
        ("mutate-base-url-proxy", _mutate_base_url_proxy),
        ("mutate-provider-remote-compat", _mutate_to_remote_compat),
    ]

    for label, mutate in mutation_cases:
        primary = ModelTarget(
            name="primary-free",
            provider="openrouter",
            model="meta/muse-ember-1.1:free",
            base_url=DEFAULT_OPENROUTER_BASE_URL,
            extra_body={"reasoning": {"effort": "low"}},
        )
        secondary = ModelTarget(
            name="secondary-free",
            provider="openrouter",
            model="nvidia/nemotron-3.5-super-vl:free",
            base_url=DEFAULT_OPENROUTER_BASE_URL,
            extra_body={"reasoning": {"enabled": False}},
        )
        spy = FakeLLM(
            responses={
                "primary-free": [_ok_outcome("p")],
                "secondary-free": [_ok_outcome("s")],
            }
        )
        router = LLMRouter(
            RouterConfig(chains={"explorer": [primary, secondary]}),
            spy,
            env={},
        )
        # Mutate secondary target after init: complete_structured must fail fast with 0 calls.
        mutate(secondary)

        with pytest.raises(PaidModelNotAllowedError):
            await router.complete_structured(
                role="explorer",
                messages=[{"role": "user", "content": "hi"}],
                response_model=_Reply,
                budget_key="src_mutate",
                daily_token_budget=10_000,
            )
        assert spy.invocations == [], f"0 transport calls expected for {label}"
        assert router.telemetry == [], f"0 attempts recorded expected for {label}"
        assert await router.budget_store.daily_total("source", "src_mutate") == 0


async def test_paid_model_guard_allows_loopback_openai_compat_and_fake_and_explicit_env_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Loopback openai_compat, fake, valid :free openrouter, and FAREN_ALLOW_PAID_MODELS=1 pass."""
    # Host helper truth table
    assert is_loopback_base_url("http://127.0.0.1:11434/v1") is True
    assert is_loopback_base_url("http://localhost:8000/v1") is True
    assert is_loopback_base_url("HTTP://LOCALHOST:8000/v1") is True
    assert is_loopback_base_url("http://[::1]:11434/v1") is True
    assert is_loopback_base_url("https://127.0.0.1/v1") is True
    assert is_loopback_base_url(None) is False
    assert is_loopback_base_url("") is False
    assert is_loopback_base_url("https://api.example.com/v1") is False
    assert is_loopback_base_url("http://127.0.0.1.evil.com/v1") is False
    assert is_loopback_base_url("http://127.0.0.1@evil.com/v1") is False
    assert is_loopback_base_url("ftp://127.0.0.1/v1") is False
    assert is_loopback_base_url("http://[::1") is False
    assert is_loopback_base_url("http://localhost:notaport/v1") is False

    assert is_openrouter_host(None) is True
    assert is_openrouter_host("https://openrouter.ai/api/v1") is True
    assert is_openrouter_host("https://OPENROUTER.AI/api/v1") is True
    assert is_openrouter_host("http://127.0.0.1:11434/v1") is False
    assert is_openrouter_host("https://evil.openrouter.ai/api/v1") is False
    assert is_openrouter_host("https://openrouter.ai.evil.com/api/v1") is False
    assert is_openrouter_host("https://openrouter.ai@evil.com/api/v1") is False
    assert is_openrouter_host("") is False
    assert is_openrouter_host("ftp://openrouter.ai/api/v1") is False

    # 1. Loopback openai_compat (Ollama / local stub) allowed without FAREN_ALLOW_PAID_MODELS.
    for url in (
        "http://127.0.0.1:11434/v1",
        "http://localhost:11434/v1",
        "http://[::1]:11434/v1",
    ):
        ollama_target = ModelTarget(
            name="local-ollama",
            provider="openai_compat",
            model="llama3.2",
            base_url=url,
        )
        assert_target_billing_allowed(ollama_target, env={})

    # 2. provider="fake" is always allowed even with paid slug and route override.
    fake_target = ModelTarget(
        name="fake-any",
        provider="fake",
        model="openai/gpt-4o",
        base_url="https://api.example.com/v1",
        extra_body={"route": "fallback"},
    )
    assert_target_billing_allowed(fake_target, env={})

    # 3. Valid OpenRouter :free target with all-:free extra_body.models passes.
    valid_or_target = ModelTarget(
        name="or-free-models",
        provider="openrouter",
        model="meta/muse-ember-1.1:free",
        base_url=None,
        extra_body={
            "reasoning": {"effort": "low"},
            "models": ["meta/muse-ember-1.1:free", "nvidia/nemotron-3.5-super-vl:free"],
        },
    )
    assert_target_billing_allowed(valid_or_target, env={})

    # 4. OpenRouter pointing at loopback is rejected without FAREN_ALLOW_PAID_MODELS=1.
    or_loopback = ModelTarget(
        name="or-loopback",
        provider="openrouter",
        model="llama3.2",
        base_url="http://127.0.0.1:11434/v1",
    )
    with pytest.raises(PaidModelNotAllowedError):
        assert_target_billing_allowed(or_loopback, env={})

    # 5. Non-"1" env values do NOT unlock paid models.
    paid_or = ModelTarget(
        name="or-paid",
        provider="openrouter",
        model="openai/gpt-4o",
        base_url=DEFAULT_OPENROUTER_BASE_URL,
        extra_body={"route": "fallback"},
    )
    remote_compat = ModelTarget(
        name="remote-compat",
        provider="openai_compat",
        model="gpt-4o",
        base_url="https://api.example.com/v1",
    )
    for falsy_value in ("0", "true", "TRUE", "yes", "1 ", ""):
        with pytest.raises(PaidModelNotAllowedError):
            assert_target_billing_allowed(paid_or, env={FAREN_ALLOW_PAID_MODELS_ENV: falsy_value})
        with pytest.raises(PaidModelNotAllowedError):
            assert_target_billing_allowed(
                remote_compat, env={FAREN_ALLOW_PAID_MODELS_ENV: falsy_value}
            )

    # 6. Explicit FAREN_ALLOW_PAID_MODELS="1" unlocks both remote openrouter & openai_compat.
    assert_target_billing_allowed(paid_or, env={FAREN_ALLOW_PAID_MODELS_ENV: "1"})
    assert_target_billing_allowed(remote_compat, env={FAREN_ALLOW_PAID_MODELS_ENV: "1"})

    # Also test process os.environ fallback when env=None on LLMRouter.
    monkeypatch.setenv(FAREN_ALLOW_PAID_MODELS_ENV, "1")
    fake = FakeLLM(responses={"or-paid": [_ok_outcome("unlocked")]})
    router = LLMRouter(RouterConfig(chains={"analyst": [paid_or]}), fake)
    res = await router.complete_structured(
        role="analyst",
        messages=[{"role": "user", "content": "hi"}],
        response_model=_Reply,
        budget_key="src_paid_ok",
    )
    assert res.parsed.answer == "unlocked"

    # Unsetting env var dynamically causes invoke-time guard on the same router to block!
    monkeypatch.delenv(FAREN_ALLOW_PAID_MODELS_ENV, raising=False)
    with pytest.raises(PaidModelNotAllowedError):
        await router.complete_structured(
            role="analyst",
            messages=[{"role": "user", "content": "hi again"}],
            response_model=_Reply,
            budget_key="src_paid_blocked",
        )
    assert len(fake.invocations) == 1


def test_default_free_router_config_sets_reasoning_extra_body_and_distinct_canary_primary() -> None:
    """default_free_router_config sets :free slugs, reasoning caps, and distinct canary primary."""
    synthetic_key = "sk-or-v1-SYNTHETIC-DEFAULT-CONFIG-KEY"
    cfg = default_free_router_config(api_key=synthetic_key)

    assert set(cfg.chains.keys()) == {"explorer", "repairer", "analyst", "canary"}

    seen_models: dict[str, dict[str, Any]] = {}
    for role, chain in cfg.chains.items():
        assert len(chain) >= 2, f"Role {role} must have primary + fallback"
        for target in chain:
            assert target.provider == "openrouter"
            assert target.base_url == DEFAULT_OPENROUTER_BASE_URL
            assert target.model.endswith(":free")
            assert target.api_key.get_secret_value() == synthetic_key
            assert "reasoning" in target.extra_body
            assert_target_billing_allowed(target, env={})
            seen_models[target.model] = target.extra_body

    # ADR-002 Spike 2 verified reasoning caps:
    assert seen_models["meta/muse-ember-1.1:free"] == {"reasoning": {"effort": "low"}}
    assert seen_models["nvidia/nemotron-3.5-super-vl:free"] == {"reasoning": {"enabled": False}}

    # Explorer vs Canary MUST use distinct primary targets for independent verification.
    explorer_primary = cfg.chains["explorer"][0]
    canary_primary = cfg.chains["canary"][0]
    assert explorer_primary.model != canary_primary.model
    assert explorer_primary.name != canary_primary.name

    # Mutating one role's target extra_body must not leak into another role's target.
    cfg.chains["explorer"][0].extra_body["custom_flag"] = True
    assert "custom_flag" not in cfg.chains["repairer"][0].extra_body

    # Router accepts default_free_router_config under default strict guard (env={}).
    router = LLMRouter(cfg, FakeLLM(), env={})
    assert len(router.config.chains) == 4


async def test_model_config_repository_round_trip_and_disabled_filtering(tmp_path: Path) -> None:
    """ModelConfigRepository persists, orders, filters disabled rows, hides keys, guards load."""
    db = Database(tmp_path / "faren.db")
    await db.initialize()
    secret_in_mem = "sk-or-v1-SYNTHETIC-NEVER-PERSIST-9999"
    fixed_now = datetime(2026, 12, 10, 8, 30, 0, tzinfo=UTC)

    explorer_primary = ModelTarget(
        name="or-muse",
        provider="openrouter",
        model="meta/muse-ember-1.1:free",
        base_url=DEFAULT_OPENROUTER_BASE_URL,
        api_key=SecretStr(secret_in_mem),
        extra_body={"reasoning": {"effort": "low"}},
        supports_structured_output=True,
        response_format_mode="json_object",
        timeout_s=25.0,
        max_tokens=2048,
    )
    explorer_fallback = ModelTarget(
        name="or-nemotron",
        provider="openrouter",
        model="nvidia/nemotron-3.5-super-vl:free",
        base_url=DEFAULT_OPENROUTER_BASE_URL,
        api_key=SecretStr(secret_in_mem),
        extra_body={"reasoning": {"enabled": False}},
        supports_structured_output=False,
        response_format_mode="prompt_fenced",
        timeout_s=40.0,
        max_tokens=4096,
    )
    canary_local = ModelTarget(
        name="local-ollama",
        provider="openai_compat",
        model="llama3.2",
        base_url="http://127.0.0.1:11434/v1",
        api_key=SecretStr("local-key-never-stored"),
        extra_body={},
        timeout_s=15.0,
        max_tokens=1024,
    )
    disabled_paid = ModelTarget(
        name="paid-disabled",
        provider="openrouter",
        model="openai/gpt-4o",
        base_url=DEFAULT_OPENROUTER_BASE_URL,
    )

    try:
        # 1. Upsert targets across roles (and verify duplicate names in one batch are rejected).
        def _seed(conn: sqlite3.Connection) -> None:
            ModelConfigRepository.upsert_targets(
                conn,
                "explorer",
                [explorer_primary, explorer_fallback],
                now=fixed_now,
            )
            ModelConfigRepository.upsert_targets(
                conn,
                "canary",
                [canary_local],
                now=fixed_now,
            )
            ModelConfigRepository.upsert_targets(
                conn,
                "analyst",
                [disabled_paid],
                enabled=False,
                now=fixed_now,
            )

        await db.run(_seed)

        # Verify raw DB never stores any API key.
        def _inspect_raw_db(conn: sqlite3.Connection) -> list[str]:
            rows = conn.execute("SELECT * FROM model_configs").fetchall()
            return ["|".join(str(cell) for cell in tuple(row)) for row in rows]

        raw_dump = "\n".join(await db.run(_inspect_raw_db))
        assert secret_in_mem not in raw_dump
        assert "local-key-never-stored" not in raw_dump

        # 2. Load chains with resolver and strict env={}: disabled paid target is filtered cleanly.
        resolved_calls: list[tuple[ProviderKind, str]] = []

        def _resolver(provider: ProviderKind, target_name: str) -> str:
            resolved_calls.append((provider, target_name))
            if provider == "openrouter":
                return "sk-or-v1-SYNTHETIC-RESOLVED-KEY"
            return ""

        loaded = await db.run(
            lambda conn: ModelConfigRepository.list_chains(
                conn,
                api_key_resolver=_resolver,
                env={},
            )
        )
        assert set(loaded.chains.keys()) == {"explorer", "canary"}
        assert [t.name for t in loaded.chains["explorer"]] == ["or-muse", "or-nemotron"]
        assert loaded.chains["explorer"][0].model == "meta/muse-ember-1.1:free"
        assert loaded.chains["explorer"][0].extra_body == {"reasoning": {"effort": "low"}}
        assert loaded.chains["explorer"][0].timeout_s == 25.0
        assert loaded.chains["explorer"][0].max_tokens == 2048
        assert loaded.chains["explorer"][0].api_key.get_secret_value() == (
            "sk-or-v1-SYNTHETIC-RESOLVED-KEY"
        )
        assert loaded.chains["explorer"][1].supports_structured_output is False
        assert loaded.chains["explorer"][1].response_format_mode == "prompt_fenced"
        assert loaded.chains["explorer"][1].extra_body == {"reasoning": {"enabled": False}}
        assert loaded.chains["canary"][0].provider == "openai_compat"
        assert loaded.chains["canary"][0].base_url == "http://127.0.0.1:11434/v1"
        assert loaded.chains["canary"][0].api_key.get_secret_value() == ""
        assert ("openrouter", "or-muse") in resolved_calls

        # 3. Re-upsert reverses priority and updates fields idempotently; disable one target.
        def _update_and_disable(conn: sqlite3.Connection) -> None:
            reordered = [
                explorer_fallback.model_copy(update={"max_tokens": 3072}),
                explorer_primary,
            ]
            ModelConfigRepository.upsert_targets(conn, "explorer", reordered, now=fixed_now)
            updated = ModelConfigRepository.set_enabled(
                conn,
                "explorer",
                "or-muse",
                False,
                now=fixed_now,
            )
            assert updated is True
            missing = ModelConfigRepository.set_enabled(
                conn,
                "explorer",
                "does-not-exist",
                False,
                now=fixed_now,
            )
            assert missing is False

        await db.run(_update_and_disable)

        loaded_after = await db.run(lambda conn: ModelConfigRepository.list_chains(conn, env={}))
        assert [t.name for t in loaded_after.chains["explorer"]] == ["or-nemotron"]
        assert loaded_after.chains["explorer"][0].max_tokens == 3072

        all_explorer_rows = await db.run(
            lambda conn: ModelConfigRepository.list_rows(
                conn, role="explorer", include_disabled=True
            )
        )
        assert [(r.target_name, r.priority, r.enabled) for r in all_explorer_rows] == [
            ("or-nemotron", 0, True),
            ("or-muse", 1, False),
        ]

        # 4. Enabling a paid target causes list_chains(env={}) to raise PaidModelNotAllowedError,
        #    while FAREN_ALLOW_PAID_MODELS="1" permits loading it.
        await db.run(
            lambda conn: ModelConfigRepository.set_enabled(
                conn, "analyst", "paid-disabled", True, now=fixed_now
            )
        )
        with pytest.raises(PaidModelNotAllowedError):
            await db.run(lambda conn: ModelConfigRepository.list_chains(conn, env={}))

        unlocked = await db.run(
            lambda conn: ModelConfigRepository.list_chains(
                conn,
                env={FAREN_ALLOW_PAID_MODELS_ENV: "1"},
            )
        )
        assert [t.model for t in unlocked.chains["analyst"]] == ["openai/gpt-4o"]

        # 5. Duplicate target names in a single upsert_targets call fail loudly.
        with pytest.raises(ValueError, match="Duplicate target name"):
            await db.run(
                lambda conn: ModelConfigRepository.upsert_targets(
                    conn,
                    "repairer",
                    [explorer_primary, explorer_primary],
                )
            )

        # 6. Corrupt enum/JSON persisted directly in SQLite fails Pydantic validation on read (b3).
        def _insert_bad_row(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO model_configs (
                    role, priority, target_name, provider, model, extra_body_json, updated_at
                ) VALUES ('explorer', 99, 'bad-json', 'openrouter', 'm:free', '[1, 2]', ?)
                """,
                ("2026-12-10T08:30:00.000000Z",),
            )

        await db.run(_insert_bad_row)
        with pytest.raises((ValueError, ValidationError)):
            await db.run(lambda conn: ModelConfigRepository.list_rows(conn, role="explorer"))

        # Verify ModelConfigRow model validation rejects unknown role / provider too.
        with pytest.raises(ValidationError):
            ModelConfigRow.model_validate(
                {
                    "role": "unknown_role",
                    "priority": 0,
                    "target_name": "x",
                    "provider": "openrouter",
                    "model": "m:free",
                    "updated_at": fixed_now,
                }
            )

        # 7. Round-trip default_free_router_config via upsert_router_config into a fresh DB.
        db_defaults = Database(tmp_path / "defaults.db")
        await db_defaults.initialize()
        try:
            default_cfg = default_free_router_config(api_key="sk-or-v1-SYNTHETIC-DEFAULT-ONLY")
            await db_defaults.run(
                lambda conn: ModelConfigRepository.upsert_router_config(
                    conn, default_cfg, now=fixed_now
                )
            )
            reloaded_defaults = await db_defaults.run(
                lambda conn: ModelConfigRepository.list_chains(
                    conn,
                    env={OPENROUTER_API_KEY_ENV: "sk-or-v1-SYNTHETIC-FROM-ENV"},
                )
            )
            assert set(reloaded_defaults.chains.keys()) == {
                "explorer",
                "repairer",
                "analyst",
                "canary",
            }
            assert (
                reloaded_defaults.chains["explorer"][0].model
                != reloaded_defaults.chains["canary"][0].model
            )
            assert reloaded_defaults.chains["explorer"][0].extra_body == {
                "reasoning": {"effort": "low"}
            }
            assert reloaded_defaults.chains["canary"][0].extra_body == {
                "reasoning": {"enabled": False}
            }
            assert (
                reloaded_defaults.chains["explorer"][0].api_key.get_secret_value()
                == "sk-or-v1-SYNTHETIC-FROM-ENV"
            )
        finally:
            await db_defaults.close()
    finally:
        await db.close()


def test_load_openrouter_api_key_reads_tmp_env_file_without_logging(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """load_openrouter_api_key reads env or tmp .env without mutating os.environ or logging."""
    assert FAREN_ALLOW_PAID_MODELS_ENV == "FAREN_ALLOW_PAID_MODELS"
    assert OPENROUTER_API_KEY_ENV == "OPENROUTER_API_KEY"
    assert DEFAULT_OPENROUTER_BASE_URL == "https://openrouter.ai/api/v1"
    assert DEFAULT_SECRETS_ENV_PATH == Path("~/.config/faren/.env")

    env_before = dict(os.environ)
    synthetic_file_key = "sk-or-v1-SYNTHETIC-FILE-KEY-ABC=123=="
    synthetic_env_key = "sk-or-v1-SYNTHETIC-ENV-KEY-987654"

    env_file = tmp_path / "faren.env"
    env_file.write_text(
        "\n".join(
            [
                "# Leading comment",
                "UNRELATED_KEY=hello",
                "# OPENROUTER_API_KEY=sk-or-v1-COMMENTED-OUT",
                f'export OPENROUTER_API_KEY="{synthetic_file_key}"  # inline comment',
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    with caplog.at_level(logging.DEBUG):
        # 1. Reads from tmp_path .env when not in env mapping.
        loaded_from_file = load_openrouter_api_key(env={}, secrets_path=env_file)
        assert loaded_from_file == synthetic_file_key

        # 2. Process env overrides file value.
        loaded_from_env = load_openrouter_api_key(
            env={OPENROUTER_API_KEY_ENV: f"  {synthetic_env_key}  "},
            secrets_path=env_file,
        )
        assert loaded_from_env == synthetic_env_key

        # 3. Blank env value falls back to file.
        loaded_blank_env = load_openrouter_api_key(
            env={OPENROUTER_API_KEY_ENV: "   "},
            secrets_path=env_file,
        )
        assert loaded_blank_env == synthetic_file_key

        # 4. Single-quoted and unquoted with inline comment.
        single_quoted = tmp_path / "single.env"
        single_quoted.write_text(
            "OPENROUTER_API_KEY='sk-or-v1-SYNTHETIC-SINGLE' # trailing\n",
            encoding="utf-8",
        )
        assert load_openrouter_api_key(env={}, secrets_path=single_quoted) == (
            "sk-or-v1-SYNTHETIC-SINGLE"
        )

        unquoted = tmp_path / "unquoted.env"
        unquoted.write_text(
            "OPENROUTER_API_KEY=sk-or-v1-SYNTHETIC-UNQUOTED   # comment\n",
            encoding="utf-8",
        )
        assert load_openrouter_api_key(env={}, secrets_path=unquoted) == (
            "sk-or-v1-SYNTHETIC-UNQUOTED"
        )

        # 5. Missing file and empty assignment return None.
        assert load_openrouter_api_key(env={}, secrets_path=tmp_path / "missing.env") is None
        blank_file = tmp_path / "blank.env"
        blank_file.write_text('OPENROUTER_API_KEY=""\n', encoding="utf-8")
        assert load_openrouter_api_key(env={}, secrets_path=blank_file) is None

    # os.environ must NEVER be mutated, and synthetic secrets must NEVER be logged or printed.
    assert dict(os.environ) == env_before
    captured = capsys.readouterr()
    combined_output = f"{captured.out}\n{captured.err}\n{caplog.text}"
    for secret in (
        synthetic_file_key,
        synthetic_env_key,
        "sk-or-v1-SYNTHETIC-SINGLE",
        "sk-or-v1-SYNTHETIC-UNQUOTED",
    ):
        assert secret not in combined_output


async def test_invoke_time_guard_blocks_mutated_target_before_http_budget_or_rpm(
    tmp_path: Path,
) -> None:
    """R7d e2e: invoke-time guard blocks mutated target before RPM, SQLite budget, or HTTP."""
    db = Database(tmp_path / "guard.db")
    await db.initialize()
    budget_store = SqliteTokenBudgetStore(db)
    rpm_limiter = KeyedRpmLimiter(requests_per_minute=1.0)

    try:
        async with FaultInjectionLLMStub() as stub:
            stub.enqueue_completion('{"answer": "should-never-be-sent"}')
            target = ModelTarget(
                name="stub-local",
                provider="openai_compat",
                model="llama3.2",
                base_url=stub.base_url,
                api_key=SecretStr("sk-or-v1-SYNTHETIC-GUARD-TEST"),
                timeout_s=5.0,
                max_tokens=256,
            )
            async with OpenAICompatTransport() as transport:
                router = LLMRouter(
                    RouterConfig(chains={"explorer": [target]}),
                    transport,
                    budget_store=budget_store,
                    rpm_limiter=rpm_limiter,
                    env={},
                )
                # Post-init mutation flips loopback openai_compat to remote openai_compat (B-R1a).
                target.base_url = "https://api.example.com/v1"
                target.model = "fake-slug:free"

                with pytest.raises(PaidModelNotAllowedError):
                    await router.complete_structured(
                        role="explorer",
                        messages=[{"role": "user", "content": "probe"}],
                        response_model=_Reply,
                        budget_key="src_guard_e2e",
                        daily_token_budget=10_000,
                    )

                assert stub.requests == []
                assert router.telemetry == []
                assert rpm_limiter.tracked_keys == frozenset()
                assert await budget_store.daily_total("source", "src_guard_e2e") == 0
                assert router.circuit_breaker.is_open("stub-local") is False

                # Mid-call mutation during self-correction validator blocks attempt 2 before HTTP.
                target.base_url = stub.base_url
                target.model = "llama3.2"
                stub.reset()
                stub.enqueue_completion('{"answer": "bad"}')
                stub.enqueue_completion('{"answer": "should-never-be-reached"}')

                async def _mutating_validator(_parsed: _Reply) -> None:
                    target.base_url = "https://api.example.com/v1"
                    raise ModelCorrectableError("force self-correction retry")

                with pytest.raises(PaidModelNotAllowedError):
                    await router.complete_structured(
                        role="explorer",
                        messages=[{"role": "user", "content": "probe-mid-call"}],
                        response_model=_Reply,
                        budget_key="src_guard_midcall",
                        daily_token_budget=10_000,
                        validator=_mutating_validator,
                    )

                assert stub.request_count == 1
    finally:
        await db.close()
