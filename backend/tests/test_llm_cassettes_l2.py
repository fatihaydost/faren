"""Offline L2 cassette recorder/replayer tests (A8, n5, Opus #16)."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError

import faren.llm as llm_pkg
from faren.llm import (
    CassetteEntry,
    CassetteFile,
    CassetteHeader,
    CassetteMissError,
    CassetteRecordedError,
    CassetteTransport,
    LLMRouter,
    LLMRouterError,
    LLMTransport,
    ModelTarget,
    OpenAICompatTransport,
    ProviderKind,
    RawLLMOutcome,
    RouterConfig,
    TransportConnectionError,
    TransportError,
    TransportProviderError,
    TransportRateLimitError,
    TransportStatusError,
    TransportTimeoutError,
    assert_cassette_json_safe,
    build_normalized_request,
    compute_request_fingerprint,
    load_cassette,
)
from tests.support.llm_stub_server import FaultInjectionLLMStub


class _ExtractionReply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    count: int


class _SpyTransport:
    """Spy LLMTransport that records call counts and raises if unexpectedly invoked."""

    def __init__(self, *, outcomes: list[RawLLMOutcome | Exception] | None = None) -> None:
        self.calls: int = 0
        self._outcomes: list[RawLLMOutcome | Exception] = list(outcomes) if outcomes else []

    async def invoke(
        self,
        target: ModelTarget,
        messages: list[dict[str, str]],
        *,
        max_tokens: int,
        temperature: float,
        timeout_s: float,
        response_format: dict[str, Any] | None,
    ) -> RawLLMOutcome:
        _ = (target, messages, max_tokens, temperature, timeout_s, response_format)
        self.calls += 1
        if not self._outcomes:
            raise AssertionError("Spy transport should never be called in offline replay mode")
        item = self._outcomes.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _tmp_files(directory: Path) -> list[Path]:
    return list(directory.glob("*.tmp"))


def _make_target(
    base_url: str | None,
    *,
    name: str = "cassette-primary",
    provider: ProviderKind = "openai_compat",
    model: str = "meta/muse-ember-1.1:free",
    api_key: str = "sk-or-v1-SYNTHETIC-CASSETTE-KEY-9876543210",
    extra_body: dict[str, Any] | None = None,
    timeout_s: float = 5.0,
    max_tokens: int = 256,
) -> ModelTarget:
    return ModelTarget(
        name=name,
        provider=provider,
        model=model,
        base_url=base_url,
        api_key=SecretStr(api_key),
        extra_body=extra_body if extra_body is not None else {"reasoning": {"effort": "low"}},
        timeout_s=timeout_s,
        max_tokens=max_tokens,
        supports_structured_output=True,
        response_format_mode="json_object",
    )


async def test_cassette_record_and_offline_replay_round_trip(tmp_path: Path) -> None:
    """Record against local FaultInjectionLLMStub, scrub secrets, then replay fully offline."""
    synthetic_key = "sk-or-v1-SYNTHETIC-CASSETTE-KEY-9876543210"
    cassette_path = tmp_path / "nested" / "round_trip.json"
    recorded_at = datetime(2026, 12, 10, 4, 15, 0, tzinfo=UTC)
    record_command = "uv run pytest -m llm_live backend/tests/test_llm_cassettes_l2.py"
    messages = [
        {"role": "system", "content": "Return strict JSON."},
        {"role": "user", "content": "Summarize scholarship notices."},
    ]
    response_format = {"type": "json_object"}

    async with FaultInjectionLLMStub() as stub:
        stub.enqueue_completion(
            '{"title": "Fall Scholarships", "count": 4}',
            finish_reason="stop",
            prompt_tokens=42,
            completion_tokens=18,
            total_tokens=60,
            reasoning_tokens=7,
            model="meta/muse-ember-1.1:free",
        )
        record_target = _make_target(stub.base_url, api_key=synthetic_key)

        async with OpenAICompatTransport() as http_transport:
            recorder = CassetteTransport(
                cassette_path,
                mode="record",
                inner_transport=http_transport,
                command=record_command,
                now_fn=lambda: recorded_at,
            )
            assert isinstance(recorder, LLMTransport)
            recorded_outcome = await recorder.invoke(
                record_target,
                messages,
                max_tokens=256,
                temperature=0.0,
                timeout_s=4.5,
                response_format=response_format,
            )

        assert stub.request_count == 1
        assert stub.requests[0].headers.get("authorization") == f"Bearer {synthetic_key}"

    # Stub server is now completely stopped — verify persisted cassette file structure & hygiene.
    assert cassette_path.exists()
    assert _tmp_files(cassette_path.parent) == []

    raw_json = cassette_path.read_text(encoding="utf-8")
    assert synthetic_key not in raw_json
    assert "sk-or-" not in raw_json
    assert "authorization" not in raw_json.lower()

    cassette_file = load_cassette(cassette_path)
    assert isinstance(cassette_file, CassetteFile)
    assert cassette_file.header.schema_version == 1
    assert cassette_file.header.recorded_at == recorded_at
    assert cassette_file.header.model == "meta/muse-ember-1.1:free"
    assert cassette_file.header.provider == "openai_compat"
    assert cassette_file.header.command == record_command
    assert len(cassette_file.entries) == 1

    entry = cassette_file.entries[0]
    assert len(entry.request_fingerprint) == 64
    assert set(entry.normalized_request.keys()) == {
        "model",
        "messages",
        "max_tokens",
        "temperature",
        "response_format",
        "extra_body",
    }
    assert entry.error is None
    assert entry.response == recorded_outcome

    # Replay offline with inner_transport=None, empty api_key, different base_url & timeout_s.
    offline_target = _make_target(
        None,
        name="offline-replay-target",
        api_key="",
        timeout_s=29.0,
    )
    replayer = CassetteTransport(cassette_path, mode="replay", inner_transport=None)
    replayed_outcome = await replayer.invoke(
        offline_target,
        messages,
        max_tokens=256,
        temperature=0.0,
        timeout_s=17.25,
        response_format=response_format,
    )
    assert replayed_outcome == recorded_outcome
    assert replayed_outcome.text == '{"title": "Fall Scholarships", "count": 4}'
    assert replayed_outcome.prompt_tokens == 42
    assert replayed_outcome.completion_tokens == 18
    assert replayed_outcome.total_tokens == 60
    assert replayed_outcome.reasoning_tokens == 7
    assert replayed_outcome.finish_reason == "stop"

    # Also replay cleanly through LLMRouter.complete_structured with zero network & empty key.
    router_target = _make_target(
        None,
        name="offline-openrouter-free",
        provider="openrouter",
        api_key="",
        timeout_s=29.0,
    )
    router_replayer = CassetteTransport(cassette_path, mode="replay", inner_transport=None)
    router = LLMRouter(
        RouterConfig(chains={"analyst": [router_target]}),
        transport=router_replayer,
    )
    router_result = await router.complete_structured(
        role="analyst",
        budget_key="source:src_l2",
        messages=messages,
        response_model=_ExtractionReply,
        max_tokens=256,
        temperature=0.0,
    )
    assert router_result.parsed == _ExtractionReply(title="Fall Scholarships", count=4)
    assert router_result.total_tokens == 60
    assert router_result.reasoning_tokens == 7


async def test_cassette_replay_miss_raises_hard_error_and_never_calls_network(
    tmp_path: Path,
) -> None:
    """Altering any normalized field or missing file raises CassetteMissError with 0 inner calls."""
    cassette_path = tmp_path / "miss_check.json"
    base_messages = [{"role": "user", "content": "Original prompt text"}]
    base_response_format = {"type": "json_object"}
    target = _make_target("http://127.0.0.1:9999/v1", api_key="sk-or-v1-SYNTHETIC-MISS-KEY-1111")

    record_spy = _SpyTransport(
        outcomes=[
            RawLLMOutcome(
                text='{"title": "OK", "count": 1}',
                finish_reason="stop",
                prompt_tokens=10,
                completion_tokens=5,
                total_tokens=15,
            )
        ]
    )
    recorder = CassetteTransport(
        cassette_path,
        mode="record",
        inner_transport=record_spy,
        command="pytest test_miss",
    )
    await recorder.invoke(
        target,
        base_messages,
        max_tokens=256,
        temperature=0.0,
        timeout_s=5.0,
        response_format=base_response_format,
    )
    assert record_spy.calls == 1

    # Replay mode with an inner spy transport MUST NEVER invoke inner_transport on miss (n5).
    replay_spy = _SpyTransport()
    replayer = CassetteTransport(cassette_path, mode="replay", inner_transport=replay_spy)

    # 1. Altered prompt message.
    with pytest.raises(CassetteMissError) as miss_exc:
        await replayer.invoke(
            target,
            [{"role": "user", "content": "Altered prompt text"}],
            max_tokens=256,
            temperature=0.0,
            timeout_s=5.0,
            response_format=base_response_format,
        )
    assert isinstance(miss_exc.value, LLMRouterError)
    assert len(miss_exc.value.request_fingerprint) == 64
    assert miss_exc.value.cassette_path == cassette_path
    assert replay_spy.calls == 0

    # 2. Altered model, max_tokens, temperature, response_format, and extra_body all miss hard.
    miss_variants: list[tuple[ModelTarget, int, float, dict[str, Any] | None]] = [
        (_make_target(None, model="other/model:free"), 256, 0.0, base_response_format),
        (target, 512, 0.0, base_response_format),
        (target, 256, 0.2, base_response_format),
        (target, 256, 0.0, None),
        (
            _make_target(None, extra_body={"reasoning": {"effort": "high"}}),
            256,
            0.0,
            base_response_format,
        ),
    ]
    for variant_target, variant_max, variant_temp, variant_fmt in miss_variants:
        with pytest.raises(CassetteMissError):
            await replayer.invoke(
                variant_target,
                base_messages,
                max_tokens=variant_max,
                temperature=variant_temp,
                timeout_s=5.0,
                response_format=variant_fmt,
            )
    assert replay_spy.calls == 0

    # 3. Nonexistent cassette file also raises CassetteMissError and never touches inner_transport.
    missing_replayer = CassetteTransport(
        tmp_path / "does_not_exist.json",
        mode="replay",
        inner_transport=replay_spy,
    )
    with pytest.raises(CassetteMissError):
        await missing_replayer.invoke(
            target,
            base_messages,
            max_tokens=256,
            temperature=0.0,
            timeout_s=5.0,
            response_format=base_response_format,
        )
    assert replay_spy.calls == 0

    # 4. Through LLMRouter, CassetteMissError propagates immediately without failing over/retrying.
    router = LLMRouter(
        RouterConfig(chains={"analyst": [target]}),
        transport=replayer,
    )
    with pytest.raises(CassetteMissError):
        await router.complete_structured(
            role="analyst",
            budget_key="source:src_miss",
            messages=[{"role": "user", "content": "Unrecorded router prompt"}],
            response_model=_ExtractionReply,
            max_tokens=256,
            temperature=0.0,
        )
    assert replay_spy.calls == 0


async def test_cassette_records_and_replays_transport_errors_with_secret_scrubbing(
    tmp_path: Path,
) -> None:
    """Recorded TransportError variants scrub echoed secrets and replay as exact subclasses."""
    synthetic_key = "sk-or-v1-SYNTHETIC-ERR-SECRET-555555"
    custom_secret = "custom-extra-token-xyz-999"
    cassette_path = tmp_path / "transport_errors.json"

    async with FaultInjectionLLMStub() as stub:
        stub.enqueue_status(
            429,
            body={"error": {"message": f"Rate limited key={synthetic_key}"}},
            retry_after="1.5",
        )
        stub.enqueue_echo_auth_error(401)
        stub.enqueue_200_error(f"Gateway failed with Authorization: Bearer {custom_secret}")

        target = _make_target(stub.base_url, api_key=synthetic_key)
        async with OpenAICompatTransport() as http_transport:
            recorder = CassetteTransport(
                cassette_path,
                mode="record",
                inner_transport=http_transport,
                command="pytest transport_errors",
                extra_secrets=(custom_secret,),
            )

            with pytest.raises(TransportRateLimitError) as err_429:
                await recorder.invoke(
                    target,
                    [{"role": "user", "content": "req-429"}],
                    max_tokens=128,
                    temperature=0.0,
                    timeout_s=5.0,
                    response_format={"type": "json_object"},
                )
            assert err_429.value.status_code == 429
            assert err_429.value.retry_after_s == pytest.approx(1.5)
            assert synthetic_key not in str(err_429.value)

            with pytest.raises(TransportStatusError) as err_401:
                await recorder.invoke(
                    target,
                    [{"role": "user", "content": "req-401"}],
                    max_tokens=128,
                    temperature=0.0,
                    timeout_s=5.0,
                    response_format={"type": "json_object"},
                )
            assert err_401.value.status_code == 401
            assert synthetic_key not in str(err_401.value)

            outcome_200_err = await recorder.invoke(
                target,
                [{"role": "user", "content": "req-200-err"}],
                max_tokens=128,
                temperature=0.0,
                timeout_s=5.0,
                response_format={"type": "json_object"},
            )
            assert outcome_200_err.provider_error is not None
            assert custom_secret not in outcome_200_err.provider_error

    raw_json = cassette_path.read_text(encoding="utf-8")
    assert synthetic_key not in raw_json
    assert custom_secret not in raw_json
    assert "sk-or-" not in raw_json
    assert "authorization" not in raw_json.lower()

    # Also test timeout, connection, provider, and base TransportError round-trip via local spy.
    err_cassette = tmp_path / "all_transport_subclasses.json"
    spy_errors = _SpyTransport(
        outcomes=[
            TransportTimeoutError(f"Timeout with key {synthetic_key}"),
            TransportConnectionError(f"Connection reset Authorization: Bearer {custom_secret}"),
            TransportProviderError(f"Malformed body for {synthetic_key}", status_code=200),
            TransportError(f"Generic wire error {custom_secret}", status_code=503),
        ]
    )
    local_target = _make_target(None, api_key=synthetic_key)
    err_recorder = CassetteTransport(
        err_cassette,
        mode="record",
        inner_transport=spy_errors,
        command=f"pytest --token={custom_secret}",
        extra_secrets=(custom_secret,),
    )
    prompts = ["t-timeout", "t-conn", "t-provider", "t-base"]
    expected_types: list[type[TransportError]] = [
        TransportTimeoutError,
        TransportConnectionError,
        TransportProviderError,
        TransportError,
    ]
    for prompt, expected_cls in zip(prompts, expected_types, strict=True):
        with pytest.raises(expected_cls):
            await err_recorder.invoke(
                local_target,
                [{"role": "user", "content": prompt}],
                max_tokens=128,
                temperature=0.0,
                timeout_s=5.0,
                response_format=None,
            )

    err_json = err_cassette.read_text(encoding="utf-8")
    assert synthetic_key not in err_json
    assert custom_secret not in err_json
    assert "authorization" not in err_json.lower()

    # Replay both cassettes completely offline with inner_transport=None.
    replayer_http = CassetteTransport(cassette_path, mode="replay", inner_transport=None)
    offline_target = _make_target(None, api_key="")

    with pytest.raises(TransportRateLimitError) as rep_429:
        await replayer_http.invoke(
            offline_target,
            [{"role": "user", "content": "req-429"}],
            max_tokens=128,
            temperature=0.0,
            timeout_s=5.0,
            response_format={"type": "json_object"},
        )
    assert rep_429.value.status_code == 429
    assert rep_429.value.retry_after_s == pytest.approx(1.5)

    with pytest.raises(TransportStatusError) as rep_401:
        await replayer_http.invoke(
            offline_target,
            [{"role": "user", "content": "req-401"}],
            max_tokens=128,
            temperature=0.0,
            timeout_s=5.0,
            response_format={"type": "json_object"},
        )
    assert type(rep_401.value) is TransportStatusError
    assert rep_401.value.status_code == 401

    rep_200 = await replayer_http.invoke(
        offline_target,
        [{"role": "user", "content": "req-200-err"}],
        max_tokens=128,
        temperature=0.0,
        timeout_s=5.0,
        response_format={"type": "json_object"},
    )
    assert rep_200.provider_error is not None
    assert custom_secret not in rep_200.provider_error

    replayer_sub = CassetteTransport(err_cassette, mode="replay", inner_transport=None)
    for prompt, expected_cls in zip(prompts, expected_types, strict=True):
        with pytest.raises(expected_cls) as rep_exc:
            await replayer_sub.invoke(
                offline_target,
                [{"role": "user", "content": prompt}],
                max_tokens=128,
                temperature=0.0,
                timeout_s=5.0,
                response_format=None,
            )
        assert type(rep_exc.value) is expected_cls
        assert synthetic_key not in str(rep_exc.value)
        assert custom_secret not in str(rep_exc.value)


async def test_cassette_multi_turn_ordered_replay_and_exhaustion(tmp_path: Path) -> None:
    """Identical request fingerprints replay in recorded FIFO order and miss once exhausted."""
    cassette_path = tmp_path / "multi_turn.json"
    target = _make_target(None, api_key="")
    prompt_a = [{"role": "user", "content": "Turn A"}]
    prompt_b = [{"role": "user", "content": "Turn B"}]

    spy = _SpyTransport(
        outcomes=[
            TransportRateLimitError("Rate limit pass 1", status_code=429, retry_after_s=0.25),
            RawLLMOutcome(text='{"title": "Pass 2", "count": 2}', finish_reason="stop"),
            RawLLMOutcome(text='{"title": "Turn B", "count": 9}', finish_reason="stop"),
        ]
    )
    recorder = CassetteTransport(
        cassette_path,
        mode="record",
        inner_transport=spy,
        command="pytest multi_turn",
    )

    with pytest.raises(TransportRateLimitError):
        await recorder.invoke(
            target,
            prompt_a,
            max_tokens=128,
            temperature=0.0,
            timeout_s=5.0,
            response_format={"type": "json_object"},
        )
    out_a2 = await recorder.invoke(
        target,
        prompt_a,
        max_tokens=128,
        temperature=0.0,
        timeout_s=5.0,
        response_format={"type": "json_object"},
    )
    out_b = await recorder.invoke(
        target,
        prompt_b,
        max_tokens=128,
        temperature=0.0,
        timeout_s=5.0,
        response_format={"type": "json_object"},
    )

    replayer = CassetteTransport(cassette_path, mode="replay", inner_transport=None)
    # Distinct fingerprint B can be replayed without disturbing A's FIFO queue.
    assert (
        await replayer.invoke(
            target,
            prompt_b,
            max_tokens=128,
            temperature=0.0,
            timeout_s=5.0,
            response_format={"type": "json_object"},
        )
        == out_b
    )
    # Fingerprint A replays entry 1 (429), then entry 2 (200), then misses hard on call 3.
    with pytest.raises(TransportRateLimitError) as rep_rl:
        await replayer.invoke(
            target,
            prompt_a,
            max_tokens=128,
            temperature=0.0,
            timeout_s=5.0,
            response_format={"type": "json_object"},
        )
    assert rep_rl.value.retry_after_s == pytest.approx(0.25)

    assert (
        await replayer.invoke(
            target,
            prompt_a,
            max_tokens=128,
            temperature=0.0,
            timeout_s=5.0,
            response_format={"type": "json_object"},
        )
        == out_a2
    )

    with pytest.raises(CassetteMissError):
        await replayer.invoke(
            target,
            prompt_a,
            max_tokens=128,
            temperature=0.0,
            timeout_s=5.0,
            response_format={"type": "json_object"},
        )

    # With allow_playback_repeats=True, the last recorded entry for a fingerprint can repeat.
    repeatable = CassetteTransport(
        cassette_path,
        mode="replay",
        inner_transport=None,
        allow_playback_repeats=True,
    )
    assert (
        await repeatable.invoke(
            target,
            prompt_b,
            max_tokens=128,
            temperature=0.0,
            timeout_s=5.0,
            response_format={"type": "json_object"},
        )
        == out_b
    )
    assert (
        await repeatable.invoke(
            target,
            prompt_b,
            max_tokens=128,
            temperature=0.0,
            timeout_s=5.0,
            response_format={"type": "json_object"},
        )
        == out_b
    )


def test_cassette_fingerprint_determinism_and_safety_guard() -> None:
    """Canonical fingerprint ignores key order, api_key, base_url, and strips Authorization keys."""
    t1 = _make_target(
        "https://openrouter.ai/api/v1",
        name="target-a",
        api_key="sk-or-v1-KEY-ONE-111111",
        extra_body={"b": 2, "a": 1, "Authorization": "Bearer sk-or-v1-LEAK-999"},
    )
    t2 = _make_target(
        "http://127.0.0.1:43210/v1",
        name="target-b",
        api_key="sk-or-v1-KEY-TWO-222222",
        extra_body={"a": 1, "b": 2, "authorization": "Bearer something-else"},
    )
    msgs = [{"role": "user", "content": "Hello"}]
    norm1 = build_normalized_request(
        t1,
        msgs,
        max_tokens=128,
        temperature=0,
        response_format={"z": True, "a": "json_object"},
    )
    norm2 = build_normalized_request(
        t2,
        msgs,
        max_tokens=128,
        temperature=-0.0,
        response_format={"a": "json_object", "z": True},
    )

    assert "Authorization" not in norm1["extra_body"]
    assert "authorization" not in norm2["extra_body"]
    assert compute_request_fingerprint(norm1) == compute_request_fingerprint(norm2)

    # Safety validator rejects raw secrets, Authorization header keys/lines, Bearer & provider keys.
    assert_cassette_json_safe(
        json.dumps({"header": {"model": "m:free"}, "entries": []}),
        secrets=("my-secret-value",),
    )

    unsafe_payloads = [
        (json.dumps({"note": "leaked my-secret-value here"}), ("my-secret-value",)),
        (json.dumps({"headers": {"Authorization": "Bearer [REDACTED]"}}), ()),
        (json.dumps({"headers": {"authorization": "token"}}), ()),
        (json.dumps({"msg": "Header Authorization: Bearer abcdef123456"}), ()),
        (json.dumps({"msg": "Header Bearer real-secret-token"}), ()),
        (json.dumps({"msg": "Key sk-or-v1-abcdefghijklmnop"}), ()),
    ]
    for payload, secrets in unsafe_payloads:
        with pytest.raises(ValueError):
            assert_cassette_json_safe(payload, secrets=secrets)


def test_cassette_models_strict_validation_and_package_exports(tmp_path: Path) -> None:
    """Cassette Pydantic models enforce strict schemas and faren.llm exports all M2b symbols."""
    # Naive datetime rejected by UtcDatetime; non-UTC aware datetime normalized to UTC.
    with pytest.raises(ValidationError):
        CassetteHeader(
            recorded_at=datetime(2026, 12, 10, 4, 0, 0),
            model="meta/muse-ember-1.1:free",
            provider="openrouter",
            command="pytest",
        )

    plus_three = timezone(timedelta(hours=3))
    hdr = CassetteHeader(
        recorded_at=datetime(2026, 12, 10, 7, 0, 0, tzinfo=plus_three),
        model="meta/muse-ember-1.1:free",
        provider="openrouter",
        command="pytest",
    )
    assert hdr.recorded_at == datetime(2026, 12, 10, 4, 0, 0, tzinfo=UTC)
    assert hdr.schema_version == 1

    with pytest.raises(ValidationError):
        CassetteHeader(
            recorded_at=datetime(2026, 12, 10, 4, 0, 0, tzinfo=UTC),
            model="   ",
            provider="openrouter",
            command="pytest",
        )
    with pytest.raises(ValidationError):
        CassetteHeader(
            recorded_at=datetime(2026, 12, 10, 4, 0, 0, tzinfo=UTC),
            model="m:free",
            provider="openrouter",
            command="pytest",
            extra_field="nope",  # type: ignore[call-arg]
        )

    valid_fp = "a" * 64
    with pytest.raises(ValidationError):
        CassetteEntry(
            request_fingerprint="not-a-sha256",
            normalized_request={},
            response=RawLLMOutcome(text="ok"),
        )
    with pytest.raises(ValidationError):
        CassetteEntry(
            request_fingerprint=valid_fp,
            normalized_request={},
            response=None,
            error=None,
        )
    with pytest.raises(ValidationError):
        CassetteEntry(
            request_fingerprint=valid_fp,
            normalized_request={},
            response=RawLLMOutcome(text="ok"),
            error=CassetteRecordedError(error_type="TransportError", message="boom"),
        )

    for bad_status in (True, 99, 600):
        with pytest.raises(ValidationError):
            CassetteRecordedError(
                error_type="TransportStatusError",
                message="bad",
                status_code=bad_status,
            )
    for bad_retry in (True, -1.0, math.nan, math.inf):
        with pytest.raises(ValidationError):
            CassetteRecordedError(
                error_type="TransportRateLimitError",
                message="bad",
                status_code=429,
                retry_after_s=bad_retry,
            )

    with pytest.raises(ValueError):
        CassetteTransport(tmp_path / "no_inner.json", mode="record", inner_transport=None)
    with pytest.raises(ValueError):
        CassetteTransport(
            tmp_path / "bad_mode.json",
            mode="invalid",  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError):
        CassetteTransport(
            tmp_path / "blank_cmd.json",
            mode="record",
            inner_transport=_SpyTransport(),
            command="   ",
        )

    # Verify all M2b public symbols are cleanly exported from faren.llm.
    expected_m2b_exports = {
        "CassetteEntry",
        "CassetteFile",
        "CassetteHeader",
        "CassetteMissError",
        "CassetteMode",
        "CassetteRecordedError",
        "CassetteTransport",
        "OpenAICompatTransport",
        "KeyedRpmLimiter",
        "LocalRpmLimitError",
        "parse_retry_after",
        "api_key_fingerprint",
        "TokenBudgetStore",
        "InMemoryTokenBudgetStore",
        "SqliteTokenBudgetStore",
        "BudgetLedgerState",
        "BudgetScope",
        "GLOBAL_BUDGET_KEY",
        "ModelConfigRepository",
        "ModelConfigRow",
        "PaidModelNotAllowedError",
        "assert_target_billing_allowed",
        "default_free_router_config",
        "load_openrouter_api_key",
        "redact_secrets",
        "SecretRedactionFilter",
        "install_secret_redaction_on_handler",
        "install_log_record_redaction",
        "assert_cassette_json_safe",
        "build_normalized_request",
        "compute_request_fingerprint",
        "load_cassette",
    }
    exported_all = set(llm_pkg.__all__)
    missing = expected_m2b_exports - exported_all
    assert not missing, f"Missing M2b exports from faren.llm.__all__: {sorted(missing)}"
    for name in expected_m2b_exports:
        assert hasattr(llm_pkg, name), f"Missing attribute faren.llm.{name}"


async def test_cassette_router_failover_replay_and_non_transport_error_safety(
    tmp_path: Path,
) -> None:
    """Record & replay multi-target LLMRouter failover and leave cassette intact on bugs."""
    key_primary = "sk-or-v1-PRIMARY-FAILOVER-KEY-111111"
    key_secondary = "sk-or-v1-SECONDARY-FAILOVER-KEY-222222"
    cassette_path = tmp_path / "failover.json"
    messages = [{"role": "user", "content": "Extract announcements"}]

    async with FaultInjectionLLMStub() as stub:
        stub.enqueue_status(
            429,
            body={"error": {"message": f"429 primary {key_primary}"}},
            retry_after="0.1",
        )
        stub.enqueue_completion(
            '{"title": "Secondary OK", "count": 3}',
            finish_reason="stop",
            prompt_tokens=20,
            completion_tokens=10,
            total_tokens=30,
            model="meta/fallback-model:free",
        )
        primary = _make_target(
            stub.base_url,
            name="primary",
            model="meta/primary-model:free",
            api_key=key_primary,
        )
        secondary = _make_target(
            stub.base_url,
            name="secondary",
            model="meta/fallback-model:free",
            api_key=key_secondary,
        )

        async with OpenAICompatTransport() as http_transport:
            recorder = CassetteTransport(
                cassette_path,
                mode="record",
                inner_transport=http_transport,
                command="pytest failover",
            )
            record_router = LLMRouter(
                RouterConfig(chains={"analyst": [primary, secondary]}),
                transport=recorder,
            )
            recorded_result = await record_router.complete_structured(
                role="analyst",
                budget_key="source:src_failover",
                messages=messages,
                response_model=_ExtractionReply,
                max_tokens=256,
                temperature=0.0,
            )
        assert stub.request_count == 2
        assert recorded_result.parsed == _ExtractionReply(title="Secondary OK", count=3)

    raw_json = cassette_path.read_text(encoding="utf-8")
    assert key_primary not in raw_json
    assert key_secondary not in raw_json
    assert "authorization" not in raw_json.lower()

    loaded = load_cassette(cassette_path)
    assert loaded.header.model == "meta/fallback-model:free"
    assert len(loaded.entries) == 2
    assert loaded.entries[0].error is not None
    assert loaded.entries[0].error.error_type == "TransportRateLimitError"
    assert loaded.entries[1].response is not None

    # Replay failover completely offline through LLMRouter with empty API keys.
    offline_primary = _make_target(
        None,
        name="primary",
        provider="openrouter",
        model="meta/primary-model:free",
        api_key="",
    )
    offline_secondary = _make_target(
        None,
        name="secondary",
        provider="openrouter",
        model="meta/fallback-model:free",
        api_key="",
    )
    replayer = CassetteTransport(cassette_path, mode="replay", inner_transport=None)
    replay_router = LLMRouter(
        RouterConfig(chains={"analyst": [offline_primary, offline_secondary]}),
        transport=replayer,
    )
    replayed_result = await replay_router.complete_structured(
        role="analyst",
        budget_key="source:src_failover",
        messages=messages,
        response_model=_ExtractionReply,
        max_tokens=256,
        temperature=0.0,
    )
    assert replayed_result.parsed == _ExtractionReply(title="Secondary OK", count=3)
    assert len(replayed_result.attempts) == 2
    assert replayed_result.attempts[0].status == "rate_limited"
    assert replayed_result.attempts[1].status == "ok"

    # Non-TransportError in record mode propagates without creating or corrupting a cassette.
    bug_path = tmp_path / "unwritten_on_bug.json"
    bug_spy = _SpyTransport(outcomes=[RuntimeError("unexpected programmer bug")])
    bug_recorder = CassetteTransport(
        bug_path,
        mode="record",
        inner_transport=bug_spy,
        command="pytest bug",
    )
    with pytest.raises(RuntimeError, match="unexpected programmer bug"):
        await bug_recorder.invoke(
            offline_primary,
            messages,
            max_tokens=128,
            temperature=0.0,
            timeout_s=5.0,
            response_format=None,
        )
    assert not bug_path.exists()
    assert _tmp_files(tmp_path) == []

    # Mutating a replayed RawLLMOutcome must not mutate in-memory cassette state.
    repeat_replayer = CassetteTransport(
        cassette_path,
        mode="replay",
        inner_transport=None,
        allow_playback_repeats=True,
    )
    first_copy = await repeat_replayer.invoke(
        offline_secondary,
        messages,
        max_tokens=256,
        temperature=0.0,
        timeout_s=5.0,
        response_format={"type": "json_object"},
    )
    first_copy.text = "MUTATED"
    second_copy = await repeat_replayer.invoke(
        offline_secondary,
        messages,
        max_tokens=256,
        temperature=0.0,
        timeout_s=5.0,
        response_format={"type": "json_object"},
    )
    assert second_copy.text == '{"title": "Secondary OK", "count": 3}'
