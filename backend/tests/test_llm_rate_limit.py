"""Tests for Retry-After parsing, pass-2 429 discipline, and per-API-key RPM limiter (A3, R7e)."""

from __future__ import annotations

import asyncio
import math
import re
import time
from datetime import UTC, datetime, timedelta, timezone
from email.utils import format_datetime
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, SecretStr

from faren.llm.fake import FakeInvocation, FakeLLM, FakeScriptedStep
from faren.llm.guards import TokenBudgetTracker
from faren.llm.models import (
    CircuitBreakerConfig,
    LLMChainExhaustedError,
    LLMRouterError,
    ModelTarget,
    RouterConfig,
)
from faren.llm.openai_transport import OpenAICompatTransport
from faren.llm.rate_limit import (
    KeyedRpmLimiter,
    LocalRpmLimitError,
    api_key_fingerprint,
    parse_retry_after,
)
from faren.llm.redaction import REDACTED_TOKEN
from faren.llm.router import (
    LLMRouter,
    RawLLMOutcome,
    TransportError,
    TransportRateLimitError,
    TransportStatusError,
)
from tests.support.llm_stub_server import FaultInjectionLLMStub


class _Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: str


def _stub_target(
    base_url: str,
    *,
    name: str,
    api_key: str = "sk-or-v1-SYNTHETIC-RL-TEST-0001",
    timeout_s: float = 5.0,
) -> ModelTarget:
    return ModelTarget(
        name=name,
        provider="openai_compat",
        model=f"stub/{name}",
        base_url=base_url,
        api_key=SecretStr(api_key),
        timeout_s=timeout_s,
        max_tokens=256,
    )


def _fake_target(
    name: str,
    *,
    api_key: str = "",
    timeout_s: float = 30.0,
) -> ModelTarget:
    return ModelTarget(
        name=name,
        provider="fake",
        model=f"fake/{name}",
        api_key=SecretStr(api_key),
        timeout_s=timeout_s,
        max_tokens=256,
    )


def _ok_outcome(answer: str = "ok") -> RawLLMOutcome:
    return RawLLMOutcome(
        text=f'{{"answer": "{answer}"}}',
        finish_reason="stop",
        prompt_tokens=20,
        completion_tokens=10,
        total_tokens=30,
    )


def test_parse_retry_after_seconds_http_date_past_and_malformed() -> None:
    """Parses non-negative delta-seconds and RFC 9110 HTTP-dates, clamping past & rejecting bad."""
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)

    # Non-negative delta-seconds (int and float, with optional surrounding whitespace).
    assert parse_retry_after("0", now_utc=now) == pytest.approx(0.0)
    assert parse_retry_after("5", now_utc=now) == pytest.approx(5.0)
    assert parse_retry_after("0.5", now_utc=now) == pytest.approx(0.5)
    assert parse_retry_after("  1.25  ", now_utc=now) == pytest.approx(1.25)
    assert parse_retry_after("120", now_utc=now) == pytest.approx(120.0)
    assert parse_retry_after(".25", now_utc=now) == pytest.approx(0.25)

    # RFC 9110 HTTP-date (IMF-fixdate future, exact now, past clamped to 0.0, asctime UTC).
    assert parse_retry_after("Thu, 10 Dec 2026 12:00:45 GMT", now_utc=now) == pytest.approx(45.0)
    assert parse_retry_after("Thu, 10 Dec 2026 12:00:00 GMT", now_utc=now) == pytest.approx(0.0)
    assert parse_retry_after("Thu, 10 Dec 2026 11:59:30 GMT", now_utc=now) == pytest.approx(0.0)
    assert parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT", now_utc=now) == pytest.approx(0.0)
    assert parse_retry_after("Thu Dec 10 12:00:15 2026", now_utc=now) == pytest.approx(15.0)

    # Non-UTC offset-aware now_utc is normalized to UTC cleanly.
    now_plus_3 = datetime(2026, 12, 10, 15, 0, 0, tzinfo=timezone(timedelta(hours=3)))
    assert parse_retry_after("Thu, 10 Dec 2026 12:00:10 GMT", now_utc=now_plus_3) == pytest.approx(
        10.0
    )

    # Default now_utc (None) works for future HTTP-date relative to current UTC clock.
    future_hdr = format_datetime(datetime.now(UTC) + timedelta(seconds=30), usegmt=True)
    parsed_live = parse_retry_after(future_hdr)
    assert parsed_live is not None
    assert 25.0 <= parsed_live <= 31.0

    # Malformed, blank, negative, and non-finite inputs return None.
    for bad in (
        None,
        "",
        "   ",
        "-1",
        "-0.5",
        "+5",
        "nan",
        "inf",
        "-inf",
        "Infinity",
        "1_000",
        "120s",
        "1e2",
        "not-a-date",
        "2026-12-10T12:00:10Z",
        "9" * 400,
        "Fri, 31 Dec 9999 23:00:00 -0500",
        "٥",
        "٥.5",
        "५",
    ):
        assert parse_retry_after(bad, now_utc=now) is None, f"Expected None for {bad!r}"

    # Naive now_utc violates the repo UTC contract and raises ValueError.
    with pytest.raises(ValueError, match="timezone-aware"):
        parse_retry_after("Thu, 10 Dec 2026 12:00:10 GMT", now_utc=datetime(2026, 12, 10, 12, 0, 0))


async def test_openai_transport_parses_429_retry_after_seconds_and_http_date() -> None:
    """OpenAICompatTransport extracts Retry-After (seconds, HTTP-date, missing/bad) on HTTP 429."""
    secret = "sk-or-v1-SYNTHETIC-429-SECRET-8888"
    future_http_date = format_datetime(datetime.now(UTC) + timedelta(seconds=30), usegmt=True)

    async with FaultInjectionLLMStub() as stub:
        stub.enqueue_status(
            429,
            body={"error": {"message": f"Rate limited for {secret}"}},
            retry_after="2.5",
        )
        stub.enqueue_status(
            429,
            body={"error": {"message": "Rate limited with HTTP-date"}},
            retry_after=future_http_date,
        )
        stub.enqueue_status(
            429,
            body={"error": {"message": "Rate limited with past date"}},
            retry_after="Wed, 21 Oct 2015 07:28:00 GMT",
        )
        stub.enqueue_status(
            429,
            body={"error": {"message": "Rate limited without header"}},
        )
        stub.enqueue_status(
            429,
            body={"error": {"message": "Rate limited with invalid header"}},
            retry_after="invalid-retry-after",
        )

        target = _stub_target(stub.base_url, name="rl-target", api_key=secret)
        async with OpenAICompatTransport() as transport:
            # 1. Numeric delta-seconds + secret redaction.
            with pytest.raises(TransportRateLimitError) as exc_sec:
                await transport.invoke(
                    target,
                    [{"role": "user", "content": "case 1"}],
                    max_tokens=64,
                    temperature=0.0,
                    timeout_s=5.0,
                    response_format=None,
                )
            assert exc_sec.value.status_code == 429
            assert exc_sec.value.retry_after_s == pytest.approx(2.5)
            assert secret not in str(exc_sec.value)
            assert REDACTED_TOKEN in str(exc_sec.value)

            # 2. Future HTTP-date.
            with pytest.raises(TransportRateLimitError) as exc_date:
                await transport.invoke(
                    target,
                    [{"role": "user", "content": "case 2"}],
                    max_tokens=64,
                    temperature=0.0,
                    timeout_s=5.0,
                    response_format=None,
                )
            assert exc_date.value.status_code == 429
            assert exc_date.value.retry_after_s is not None
            assert 25.0 <= exc_date.value.retry_after_s <= 31.0

            # 3. Past HTTP-date clamped to 0.0.
            with pytest.raises(TransportRateLimitError) as exc_past:
                await transport.invoke(
                    target,
                    [{"role": "user", "content": "case 3"}],
                    max_tokens=64,
                    temperature=0.0,
                    timeout_s=5.0,
                    response_format=None,
                )
            assert exc_past.value.retry_after_s == pytest.approx(0.0)

            # 4. Missing Retry-After -> None.
            with pytest.raises(TransportRateLimitError) as exc_none:
                await transport.invoke(
                    target,
                    [{"role": "user", "content": "case 4"}],
                    max_tokens=64,
                    temperature=0.0,
                    timeout_s=5.0,
                    response_format=None,
                )
            assert exc_none.value.retry_after_s is None

            # 5. Malformed Retry-After -> None.
            with pytest.raises(TransportRateLimitError) as exc_bad:
                await transport.invoke(
                    target,
                    [{"role": "user", "content": "case 5"}],
                    max_tokens=64,
                    temperature=0.0,
                    timeout_s=5.0,
                    response_format=None,
                )
            assert exc_bad.value.retry_after_s is None

        assert stub.request_count == 5


async def test_router_429_failover_under_2s_and_never_sleeps_before_trying_next_target() -> None:
    """Pass-1 429 with Retry-After=0.5 fails over immediately (0 sleep, < 0.5s) to Target 2."""
    async with FaultInjectionLLMStub() as stub1, FaultInjectionLLMStub() as stub2:
        stub1.enqueue_status(
            429,
            body={"error": {"message": "Target 1 rate limited"}},
            retry_after="0.5",
        )
        stub2.enqueue_completion('{"answer": "from-target-2"}')

        target1 = _stub_target(stub1.base_url, name="target-1")
        target2 = _stub_target(stub2.base_url, name="target-2")
        sleep_calls: list[float] = []

        async def tracking_sleep(seconds: float) -> None:
            sleep_calls.append(seconds)
            await asyncio.sleep(seconds)

        async with OpenAICompatTransport() as transport:
            router = LLMRouter(
                RouterConfig(chains={"analyst": [target1, target2]}, pass_backoff_s=0.05),
                transport=transport,
                sleep_fn=tracking_sleep,
            )

            started = time.monotonic()
            result = await router.complete_structured(
                role="analyst",
                messages=[{"role": "user", "content": "failover immediately"}],
                response_model=_Reply,
                budget_key="src_429_fast_failover",
            )
            elapsed_s = time.monotonic() - started

        assert result.parsed == _Reply(answer="from-target-2")
        assert result.target_name == "target-2"
        assert [a.status for a in result.attempts] == ["rate_limited", "ok"]
        assert stub1.request_count == 1
        assert stub2.request_count == 1
        assert sleep_calls == []
        assert elapsed_s < 0.5


async def test_router_skips_target_in_pass2_when_retry_after_exceeds_deadline_or_missing() -> None:
    """Pass-2 skips 429 targets when Retry-After >= deadline or missing, but retries 503."""
    async with FaultInjectionLLMStub() as stub1, FaultInjectionLLMStub() as stub2:
        async with OpenAICompatTransport() as transport:
            # (a) Retry-After: 120 with call_deadline_s=30 -> zero 2nd request to Target 1, 0 sleep.
            stub1.enqueue_status(429, retry_after="120")
            sleep_calls_a: list[float] = []

            async def record_sleep_a(seconds: float) -> None:
                sleep_calls_a.append(seconds)

            t1_a = _stub_target(stub1.base_url, name="t1-long-ra")
            router_a = LLMRouter(
                RouterConfig(
                    chains={"repairer": [t1_a]},
                    call_deadline_s=30.0,
                    pass_backoff_s=0.05,
                ),
                transport=transport,
                sleep_fn=record_sleep_a,
            )
            with pytest.raises(LLMChainExhaustedError) as exc_a:
                await router_a.complete_structured(
                    role="repairer",
                    messages=[{"role": "user", "content": "long retry-after"}],
                    response_model=_Reply,
                    budget_key="src_long_ra",
                    call_deadline_s=30.0,
                )
            assert stub1.request_count == 1
            assert sleep_calls_a == []
            assert [a.status for a in exc_a.value.attempts] == ["rate_limited"]

            # (b) 429 with no Retry-After -> zero 2nd request in pass 2, 0 sleep.
            stub1.reset()
            stub1.enqueue_status(429)
            sleep_calls_b: list[float] = []

            async def record_sleep_b(seconds: float) -> None:
                sleep_calls_b.append(seconds)

            t1_b = _stub_target(stub1.base_url, name="t1-no-ra")
            router_b = LLMRouter(
                RouterConfig(
                    chains={"repairer": [t1_b]},
                    call_deadline_s=30.0,
                    pass_backoff_s=0.05,
                ),
                transport=transport,
                sleep_fn=record_sleep_b,
            )
            with pytest.raises(LLMChainExhaustedError) as exc_b:
                await router_b.complete_structured(
                    role="repairer",
                    messages=[{"role": "user", "content": "no retry-after"}],
                    response_model=_Reply,
                    budget_key="src_no_ra",
                )
            assert stub1.request_count == 1
            assert sleep_calls_b == []
            assert [a.status for a in exc_b.value.attempts] == ["rate_limited"]

            # (c) Mixed chain: Target 1 gets 429 Retry-After: 120, Target 2 gets 503 ->
            # Pass 2 skips Target 1 completely (0 extra req, 0 Retry-After sleep) & retries T2.
            stub1.reset()
            stub2.reset()
            stub1.enqueue_status(429, retry_after="120")
            stub2.enqueue_status(503)
            stub2.enqueue_completion('{"answer": "t2-pass2-ok"}')

            sleep_calls_c: list[float] = []

            async def record_sleep_c(seconds: float) -> None:
                sleep_calls_c.append(seconds)

            t1_c = _stub_target(stub1.base_url, name="t1-skip")
            t2_c = _stub_target(stub2.base_url, name="t2-503")
            router_c = LLMRouter(
                RouterConfig(
                    chains={"repairer": [t1_c, t2_c]},
                    call_deadline_s=30.0,
                    pass_backoff_s=0.02,
                ),
                transport=transport,
                sleep_fn=record_sleep_c,
            )
            res_c = await router_c.complete_structured(
                role="repairer",
                messages=[{"role": "user", "content": "mixed pass2"}],
                response_model=_Reply,
                budget_key="src_mixed_503",
                call_deadline_s=30.0,
            )
            assert res_c.parsed == _Reply(answer="t2-pass2-ok")
            assert res_c.target_name == "t2-503"
            assert stub1.request_count == 1
            assert stub2.request_count == 2
            assert sleep_calls_c == [pytest.approx(0.02)]
            assert [a.status for a in res_c.attempts] == ["rate_limited", "server_error", "ok"]

    # (d) Exact boundary retry_at == deadline skips Target 1 without sleeping, while a Retry-After
    # that already elapsed during Target 2's pass-1 attempt is STILL eligible with 0 wait!
    now = 100.0
    sleep_calls_d: list[float] = []

    def fake_clock() -> float:
        return now

    async def advancing_sleep(seconds: float) -> None:
        nonlocal now
        sleep_calls_d.append(seconds)
        now += seconds

    def advance(delta: float) -> Any:
        def _hook(_inv: FakeInvocation) -> None:
            nonlocal now
            now += delta

        return _hook

    # Sub-case d1: retry_at == deadline (now=100, deadline=110, Retry-After=10.0) -> skipped!
    fake_eq = FakeLLM(
        responses={
            "eq-target": [
                TransportRateLimitError("429 exact deadline", retry_after_s=10.0),
                _ok_outcome("unreachable"),
            ]
        }
    )
    router_eq = LLMRouter(
        RouterConfig(chains={"canary": [_fake_target("eq-target")]}, call_deadline_s=10.0),
        fake_eq,
        clock=fake_clock,
        sleep_fn=advancing_sleep,
    )
    with pytest.raises(LLMChainExhaustedError):
        await router_eq.complete_structured(
            role="canary",
            messages=[{"role": "user", "content": "exact boundary"}],
            response_model=_Reply,
            budget_key="src_eq_boundary",
            call_deadline_s=10.0,
        )
    assert fake_eq.call_count == 1
    assert sleep_calls_d == []

    # Sub-case d2: Target 1 returns 429 Retry-After=5.0 at t=100 (retry_at=105 < deadline=110).
    # Target 2 takes 6.0s (now=106, remaining=4.0 < 5.0 raw Retry-After!) and returns 503.
    # Because retry_at (105) < deadline (110) and already elapsed (105 <= 106), Pass 2 retries
    # Target 1 immediately with 0 sleep!
    now = 100.0
    sleep_calls_d.clear()
    fake_elapsed = FakeLLM(
        responses={
            "t1": [
                TransportRateLimitError("429 short relative to call start", retry_after_s=5.0),
                _ok_outcome("retry-at-already-elapsed"),
            ],
            "t2": [
                FakeScriptedStep(
                    result=TransportStatusError(503, "slow 503"),
                    on_invoke=advance(6.0),
                ),
            ],
        }
    )
    router_elapsed = LLMRouter(
        RouterConfig(
            chains={"canary": [_fake_target("t1"), _fake_target("t2")]},
            call_deadline_s=10.0,
            pass_backoff_s=0.0,
        ),
        fake_elapsed,
        clock=fake_clock,
        sleep_fn=advancing_sleep,
    )
    res_elapsed = await router_elapsed.complete_structured(
        role="canary",
        messages=[{"role": "user", "content": "already elapsed retry_at"}],
        response_model=_Reply,
        budget_key="src_elapsed_retry_at",
        call_deadline_s=10.0,
    )
    assert res_elapsed.parsed == _Reply(answer="retry-at-already-elapsed")
    assert res_elapsed.target_name == "t1"
    assert sleep_calls_d == []
    assert [a.target_name for a in res_elapsed.attempts] == ["t1", "t2", "t1"]


async def test_router_waits_for_short_retry_after_in_pass2_only_after_chain_exhausted() -> None:
    """Target 1 429 Retry-After=0.05 -> Target 2 503 -> pass 2 waits remaining <= 0.05s & wins."""
    # Part 1: Deterministic fake clock + advancing sleep verifies exact remaining wait calculation.
    now = 500.0
    sleep_calls: list[float] = []
    sleeps_seen_before_t2: list[float] = []
    t1_retry_timestamp: float | None = None

    def fake_clock() -> float:
        return now

    async def advancing_sleep(seconds: float) -> None:
        nonlocal now
        sleep_calls.append(seconds)
        now += seconds

    def on_t1_pass1(_inv: FakeInvocation) -> None:
        nonlocal now
        now += 0.005  # clock_at_429 = 500.005 -> retry_at = 500.055

    def on_t2_pass1(_inv: FakeInvocation) -> None:
        nonlocal now
        sleeps_seen_before_t2.extend(sleep_calls)
        now += 0.015  # pass 1 finishes at 500.020 -> remaining wait to retry_at is 0.035s

    def on_t1_pass2(_inv: FakeInvocation) -> None:
        nonlocal t1_retry_timestamp
        t1_retry_timestamp = now

    fake = FakeLLM(
        responses={
            "target-1": [
                FakeScriptedStep(
                    result=TransportRateLimitError("429 brief", retry_after_s=0.05),
                    on_invoke=on_t1_pass1,
                ),
                FakeScriptedStep(
                    result=_ok_outcome("recovered-pass2"),
                    on_invoke=on_t1_pass2,
                ),
            ],
            "target-2": [
                FakeScriptedStep(
                    result=TransportStatusError(503, "t2 down"),
                    on_invoke=on_t2_pass1,
                ),
            ],
        }
    )

    router = LLMRouter(
        RouterConfig(
            chains={"repairer": [_fake_target("target-1"), _fake_target("target-2")]},
            call_deadline_s=10.0,
            pass_backoff_s=0.0,
        ),
        fake,
        clock=fake_clock,
        sleep_fn=advancing_sleep,
    )
    result = await router.complete_structured(
        role="repairer",
        messages=[{"role": "user", "content": "wait in pass 2"}],
        response_model=_Reply,
        budget_key="src_short_ra_fake_clock",
    )

    assert result.parsed == _Reply(answer="recovered-pass2")
    assert result.target_name == "target-1"
    assert sleeps_seen_before_t2 == []  # 0 sleep before trying Target 2 in pass 1.
    assert sleep_calls == [pytest.approx(0.035)]  # Only remaining wait (<= 0.05s), not full 0.05s!
    assert sum(sleep_calls) <= 0.05
    assert t1_retry_timestamp == pytest.approx(500.055)
    assert [a.target_name for a in result.attempts] == ["target-1", "target-2", "target-1"]
    assert [a.status for a in result.attempts] == ["rate_limited", "server_error", "ok"]

    # Part 2: Circuit-open Target 1 in pass 2 MUST NOT sleep for Retry-After before skipping!
    now_cb = 800.0
    sleep_calls_cb: list[float] = []

    def fake_clock_cb() -> float:
        return now_cb

    async def advancing_sleep_cb(seconds: float) -> None:
        nonlocal now_cb
        sleep_calls_cb.append(seconds)
        now_cb += seconds

    fake_cb = FakeLLM(
        responses={
            "t1-cb": [
                TransportRateLimitError("429 trips CB", retry_after_s=4.0),
                _ok_outcome("unreachable"),
            ],
            "t2-cb": [
                TransportStatusError(503, "t2 503"),
                _ok_outcome("t2-recovered"),
            ],
        }
    )
    router_cb = LLMRouter(
        RouterConfig(
            chains={"repairer": [_fake_target("t1-cb"), _fake_target("t2-cb")]},
            circuit_breaker=CircuitBreakerConfig(failure_threshold=2, cooldown_seconds=60.0),
            call_deadline_s=30.0,
            pass_backoff_s=0.0,
        ),
        fake_cb,
        clock=fake_clock_cb,
        sleep_fn=advancing_sleep_cb,
    )
    # Seed 1 prior failure so t1-cb's pass-1 429 trips its CB while t2-cb remains eligible.
    router_cb.circuit_breaker.record_failure("t1-cb")
    res_cb = await router_cb.complete_structured(
        role="repairer",
        messages=[{"role": "user", "content": "cb open skip sleep"}],
        response_model=_Reply,
        budget_key="src_cb_open_skip_sleep",
    )
    assert res_cb.parsed == _Reply(answer="t2-recovered")
    assert res_cb.target_name == "t2-cb"
    assert sleep_calls_cb == []
    assert len(fake_cb.invocations_for("t1-cb")) == 1

    # Part 3: Real FaultInjectionLLMStub + OpenAICompatTransport end-to-end pass-2 recovery
    # with fake clock + fake sleep verifying wire Retry-After header flows all the way to pass 2.
    now_wire = 900.0
    sleep_calls_wire: list[float] = []

    def fake_clock_wire() -> float:
        return now_wire

    async def advancing_sleep_wire(seconds: float) -> None:
        nonlocal now_wire
        sleep_calls_wire.append(seconds)
        now_wire += seconds

    async with FaultInjectionLLMStub() as stub1, FaultInjectionLLMStub() as stub2:
        stub1.enqueue_status(429, retry_after="0.05")
        stub1.enqueue_completion('{"answer": "wire-pass2-ok"}')
        stub2.enqueue_status(503)

        t1_wire = _stub_target(stub1.base_url, name="wire-t1")
        t2_wire = _stub_target(stub2.base_url, name="wire-t2")
        async with OpenAICompatTransport() as transport:
            router_wire = LLMRouter(
                RouterConfig(
                    chains={"repairer": [t1_wire, t2_wire]},
                    call_deadline_s=10.0,
                    pass_backoff_s=0.0,
                ),
                transport=transport,
                clock=fake_clock_wire,
                sleep_fn=advancing_sleep_wire,
            )
            res_wire = await router_wire.complete_structured(
                role="repairer",
                messages=[{"role": "user", "content": "wire pass2 retry-after"}],
                response_model=_Reply,
                budget_key="src_wire_pass2_ra",
            )

        assert res_wire.parsed == _Reply(answer="wire-pass2-ok")
        assert res_wire.target_name == "wire-t1"
        assert stub1.request_count == 2
        assert stub2.request_count == 1
        assert sleep_calls_wire == [pytest.approx(0.05)]
        assert [a.status for a in res_wire.attempts] == ["rate_limited", "server_error", "ok"]


def test_api_key_fingerprint_is_deterministic_prefixed_and_never_exposes_raw_key() -> None:
    """api_key_fingerprint returns 'key:<12-hex>' deterministically without exposing raw keys."""
    key_a = "sk-or-v1-SYNTHETIC-RPM-KEY-ALPHA-0001"
    key_b = "sk-or-v1-SYNTHETIC-RPM-KEY-BETA-0002"

    fp_a = api_key_fingerprint(key_a)
    fp_a_repeat = api_key_fingerprint(key_a)
    fp_b = api_key_fingerprint(key_b)
    fp_empty = api_key_fingerprint("")

    assert fp_a == fp_a_repeat
    assert fp_a != fp_b
    assert fp_a != fp_empty
    for fp in (fp_a, fp_b, fp_empty):
        assert re.fullmatch(r"key:[0-9a-f]{12}", fp) is not None
    assert key_a not in fp_a
    assert "ALPHA" not in fp_a
    assert "sk-or" not in fp_a

    with pytest.raises(TypeError):
        api_key_fingerprint(12345)  # type: ignore[arg-type]


async def test_keyed_rpm_limiter_enforces_rate_per_api_key_with_fake_clock() -> None:
    """12 RPM (burst=2): calls 1-2 immediate, calls 3-5 sleep 5s each; distinct keys isolated."""
    now = 100.0
    sleep_calls: list[float] = []

    def fake_clock() -> float:
        return now

    async def advancing_sleep(seconds: float) -> None:
        nonlocal now
        sleep_calls.append(seconds)
        now += seconds

    limiter = KeyedRpmLimiter(
        12.0,
        burst=2,
        clock=fake_clock,
        sleep_fn=advancing_sleep,
    )

    raw_key_a = "sk-or-v1-SYNTHETIC-BUCKET-ALPHA-1111"
    raw_key_b = "sk-or-v1-SYNTHETIC-BUCKET-BETA-2222"
    fp_a = api_key_fingerprint(raw_key_a)
    fp_b = api_key_fingerprint(raw_key_b)

    # Key A: 5 calls at 12 RPM (5s/token), burst=2 -> [0, 0, 5, 5, 5].
    waits_a: list[float] = []
    departures_a: list[float] = []
    for _ in range(5):
        waited = await limiter.acquire(fp_a)
        waits_a.append(waited)
        departures_a.append(now)

    assert waits_a == [
        pytest.approx(0.0),
        pytest.approx(0.0),
        pytest.approx(5.0),
        pytest.approx(5.0),
        pytest.approx(5.0),
    ]
    assert sleep_calls == [pytest.approx(5.0), pytest.approx(5.0), pytest.approx(5.0)]
    assert departures_a == [
        pytest.approx(100.0),
        pytest.approx(100.0),
        pytest.approx(105.0),
        pytest.approx(110.0),
        pytest.approx(115.0),
    ]

    # Key B has its own independent bucket -> first 2 calls are immediate at t=115.0!
    sleep_calls_before_b = len(sleep_calls)
    waits_b = [await limiter.acquire(fp_b), await limiter.acquire(fp_b)]
    assert waits_b == [pytest.approx(0.0), pytest.approx(0.0)]
    assert len(sleep_calls) == sleep_calls_before_b

    # Raw API keys must NEVER appear in limiter dict keys or tracked_keys.
    assert limiter.tracked_keys == frozenset({fp_a, fp_b})
    for internal_val in limiter.__dict__.values():
        if isinstance(internal_val, dict):
            for key in internal_val:
                assert raw_key_a not in str(key)
                assert raw_key_b not in str(key)

    # Steady-state rate proof: default burst=1 at 12 RPM leaves <= 12 requests in any 60s window.
    now_steady = 0.0

    def steady_clock() -> float:
        return now_steady

    async def steady_sleep(seconds: float) -> None:
        nonlocal now_steady
        now_steady += seconds

    steady_limiter = KeyedRpmLimiter(12.0, clock=steady_clock, sleep_fn=steady_sleep)
    steady_timestamps: list[float] = []
    for _ in range(25):
        await steady_limiter.acquire(fp_a)
        steady_timestamps.append(now_steady)

    for start_ts in steady_timestamps:
        in_window = [ts for ts in steady_timestamps if start_ts <= ts < start_ts + 60.0]
        assert len(in_window) <= 12

    # Concurrent coroutines on the same key must NOT double-spend the burst!
    now_conc = 500.0
    conc_sleeps: list[float] = []

    def conc_clock() -> float:
        return now_conc

    async def conc_sleep(seconds: float) -> None:
        conc_sleeps.append(seconds)
        await asyncio.sleep(0)

    conc_limiter = KeyedRpmLimiter(
        12.0,
        burst=2,
        clock=conc_clock,
        sleep_fn=conc_sleep,
    )
    conc_waits = await asyncio.gather(
        conc_limiter.acquire(fp_a),
        conc_limiter.acquire(fp_a),
        conc_limiter.acquire(fp_a),
        conc_limiter.acquire(fp_a),
    )
    assert sorted(conc_waits) == [
        pytest.approx(0.0),
        pytest.approx(0.0),
        pytest.approx(5.0),
        pytest.approx(10.0),
    ]
    assert sorted(conc_sleeps) == [pytest.approx(5.0), pytest.approx(10.0)]

    # Tight deadline raises LocalRpmLimitError immediately without sleeping or mutating bucket.
    sleep_count_before_reject = len(conc_sleeps)
    with pytest.raises(LocalRpmLimitError) as rpm_exc:
        await conc_limiter.acquire(fp_a, deadline=now_conc + 2.0)
    assert isinstance(rpm_exc.value, LLMRouterError)
    assert not isinstance(rpm_exc.value, TransportError)
    assert rpm_exc.value.wait_s == pytest.approx(15.0)
    assert len(conc_sleeps) == sleep_count_before_reject

    # Exact deadline boundary (wait_s == remaining) also rejects immediately without sleeping.
    with pytest.raises(LocalRpmLimitError) as eq_exc:
        await conc_limiter.acquire(fp_a, deadline=now_conc + 15.0)
    assert eq_exc.value.wait_s == pytest.approx(15.0)
    assert len(conc_sleeps) == sleep_count_before_reject

    # Cancellation during sleep rolls back the uncontended reservation so token is not leaked.
    now_cancel = 200.0
    sleep_started = asyncio.Event()
    release_sleep = asyncio.Event()

    async def blocking_sleep(seconds: float) -> None:
        _ = seconds
        sleep_started.set()
        await release_sleep.wait()

    cancel_limiter = KeyedRpmLimiter(
        6.0,
        burst=1,
        clock=lambda: now_cancel,
        sleep_fn=blocking_sleep,
    )
    assert await cancel_limiter.acquire(fp_a) == pytest.approx(0.0)
    waiter_task = asyncio.create_task(cancel_limiter.acquire(fp_a))
    await sleep_started.wait()
    waiter_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter_task
    # Because waiter_task cancelled cleanly, next caller still sees 10.0s wait (not 20.0s!).
    with pytest.raises(LocalRpmLimitError) as after_cancel:
        await cancel_limiter.acquire(fp_a, deadline=now_cancel + 5.0)
    assert after_cancel.value.wait_s == pytest.approx(10.0)

    # Invalid constructor and acquire arguments raise ValueError.
    for bad_rpm in (0, 0.0, -5.0, math.nan, math.inf, -math.inf, True, False):
        with pytest.raises(ValueError):
            KeyedRpmLimiter(bad_rpm)
    for bad_burst in (0, -1, True, False):
        with pytest.raises(ValueError):
            KeyedRpmLimiter(12.0, burst=bad_burst)
    with pytest.raises(ValueError):
        await limiter.acquire("   ")
    for bad_deadline in (math.nan, math.inf, -math.inf, True):
        with pytest.raises(ValueError):
            await limiter.acquire(fp_a, deadline=bad_deadline)


async def test_router_with_rpm_limiter_respects_call_deadline_and_never_trips_circuit_breaker() -> (
    None
):
    """Local RPM abort avoids oversleeping/network/budget, logs rate_limited_local, keeps CB OK."""
    # Part 1: Single target at 6 RPM (10s/token, burst=1). Call 1 consumes burst token;
    # Call 2 with call_deadline_s=2.0 aborts fast (0 sleep, 0 network, 0 budget, CB stays closed).
    now = 1_000.0
    sleep_calls: list[float] = []

    def fake_clock() -> float:
        return now

    async def advancing_sleep(seconds: float) -> None:
        nonlocal now
        sleep_calls.append(seconds)
        now += seconds

    secret_a = "sk-or-v1-SYNTHETIC-ROUTER-RPM-A-9999"
    target_a = _fake_target("rpm-primary", api_key=secret_a, timeout_s=30.0)

    limiter = KeyedRpmLimiter(
        6.0,
        burst=1,
        clock=fake_clock,
        sleep_fn=advancing_sleep,
    )
    fake = FakeLLM(
        responses={
            "rpm-primary": [
                _ok_outcome("first-call-ok"),
                _ok_outcome("must-not-be-called"),
            ]
        }
    )
    budget = TokenBudgetTracker()
    router = LLMRouter(
        RouterConfig(
            chains={"repairer": [target_a]},
            circuit_breaker=CircuitBreakerConfig(failure_threshold=2, cooldown_seconds=60.0),
            pass_backoff_s=0.05,
            call_deadline_s=2.0,
        ),
        fake,
        budget_tracker=budget,
        clock=fake_clock,
        sleep_fn=advancing_sleep,
        rpm_limiter=limiter,
    )

    res1 = await router.complete_structured(
        role="repairer",
        messages=[{"role": "user", "content": "call 1"}],
        response_model=_Reply,
        budget_key="src_rpm_solo",
        daily_token_budget=10_000,
        call_deadline_s=2.0,
    )
    assert res1.parsed == _Reply(answer="first-call-ok")
    assert fake.call_count == 1
    assert sleep_calls == []
    used_after_call1 = budget.used_today("src_rpm_solo")
    assert used_after_call1 == 30

    # Issue 3 consecutive calls while next token requires 10s > 2s deadline (> CB threshold=2!).
    # Each call must abort immediately with 0 sleep, 0 network calls, 0 budget reserved,
    # status="rate_limited_local", and NEVER trip the circuit breaker (b2)!
    for idx in range(3):
        with pytest.raises(LLMChainExhaustedError) as exc_info:
            await router.complete_structured(
                role="repairer",
                messages=[{"role": "user", "content": f"blocked call {idx}"}],
                response_model=_Reply,
                budget_key="src_rpm_solo",
                daily_token_budget=10_000,
                call_deadline_s=2.0,
            )
        err = exc_info.value
        assert [a.status for a in err.attempts] == ["rate_limited_local"]
        assert err.attempts[0].error_type == "LocalRpmLimitError"
        assert err.attempts[0].http_status is None
        assert isinstance(err.last_exception, LocalRpmLimitError)
        assert err.last_exception.wait_s == pytest.approx(10.0)
        assert secret_a not in str(err)
        assert secret_a not in (err.attempts[0].error_message or "")
        assert router.circuit_breaker.is_open("rpm-primary") is False

    assert fake.call_count == 1
    assert sleep_calls == []
    assert budget.used_today("src_rpm_solo") == used_after_call1
    assert budget.reserved_today("src_rpm_solo") == 0

    # Ordering proof: even with daily_token_budget=0 (which would raise BudgetExceededError if
    # checked first), rpm_limiter.acquire runs BEFORE budget reservation and aborts with
    # rate_limited_local instead of BudgetExceededError!
    with pytest.raises(LLMChainExhaustedError) as zero_budget_exc:
        await router.complete_structured(
            role="repairer",
            messages=[{"role": "user", "content": "rpm before budget"}],
            response_model=_Reply,
            budget_key="src_rpm_zero_budget",
            daily_token_budget=0,
            call_deadline_s=2.0,
        )
    assert [a.status for a in zero_budget_exc.value.attempts] == ["rate_limited_local"]
    assert budget.reserved_today("src_rpm_zero_budget") == 0

    # Part 2: Failover to secondary target holding a DIFFERENT API key succeeds immediately!
    secret_b = "sk-or-v1-SYNTHETIC-ROUTER-RPM-B-8888"
    target_b = _fake_target("rpm-secondary", api_key=secret_b, timeout_s=30.0)
    fake_failover = FakeLLM(
        responses={
            "rpm-primary": [_ok_outcome("primary-unreachable")],
            "rpm-secondary": [_ok_outcome("secondary-different-key-ok")],
        }
    )
    router_failover = LLMRouter(
        RouterConfig(
            chains={"analyst": [target_a, target_b]},
            circuit_breaker=CircuitBreakerConfig(failure_threshold=2, cooldown_seconds=60.0),
            pass_backoff_s=0.05,
            call_deadline_s=2.0,
        ),
        fake_failover,
        clock=fake_clock,
        sleep_fn=advancing_sleep,
        rpm_limiter=limiter,
    )
    res_failover = await router_failover.complete_structured(
        role="analyst",
        messages=[{"role": "user", "content": "failover to key B"}],
        response_model=_Reply,
        budget_key="src_rpm_failover",
        call_deadline_s=2.0,
    )
    assert res_failover.parsed == _Reply(answer="secondary-different-key-ok")
    assert res_failover.target_name == "rpm-secondary"
    assert [a.status for a in res_failover.attempts] == ["rate_limited_local", "ok"]
    assert fake_failover.invocations_for("rpm-primary") == []
    assert len(fake_failover.invocations_for("rpm-secondary")) == 1
    assert sleep_calls == []
    assert router_failover.circuit_breaker.is_open("rpm-primary") is False

    # Part 3: Mixed chain where primary is locally RPM-denied and secondary gets 503 in pass 1 ->
    # pass 2 skips primary cleanly (no extra rate_limited_local attempt) and retries secondary!
    now_mix = 2_000.0
    mix_sleeps: list[float] = []

    def mix_clock() -> float:
        return now_mix

    async def mix_sleep(seconds: float) -> None:
        nonlocal now_mix
        mix_sleeps.append(seconds)
        now_mix += seconds

    # Pre-exhaust key A (burst=2 on 6 RPM -> 10s/token) so primary requires 10s wait > 3s deadline
    # while key B has 2 immediate burst tokens for pass 1 (503) + pass 2 (200).
    mix_limiter = KeyedRpmLimiter(6.0, burst=2, clock=mix_clock, sleep_fn=mix_sleep)
    await mix_limiter.acquire(api_key_fingerprint(secret_a))
    await mix_limiter.acquire(api_key_fingerprint(secret_a))

    fake_mix = FakeLLM(
        responses={
            "rpm-primary": [_ok_outcome("unreachable")],
            "rpm-secondary": [
                TransportStatusError(503, "temp 503"),
                _ok_outcome("secondary-pass2-ok"),
            ],
        }
    )
    router_mix = LLMRouter(
        RouterConfig(
            chains={"repairer": [target_a, target_b]},
            pass_backoff_s=0.05,
            call_deadline_s=3.0,
        ),
        fake_mix,
        clock=mix_clock,
        sleep_fn=mix_sleep,
        rpm_limiter=mix_limiter,
    )
    res_mix = await router_mix.complete_structured(
        role="repairer",
        messages=[{"role": "user", "content": "mixed pass2"}],
        response_model=_Reply,
        budget_key="src_rpm_mix",
        call_deadline_s=3.0,
    )
    assert res_mix.parsed == _Reply(answer="secondary-pass2-ok")
    assert [a.target_name for a in res_mix.attempts] == [
        "rpm-primary",
        "rpm-secondary",
        "rpm-secondary",
    ]
    assert [a.status for a in res_mix.attempts] == ["rate_limited_local", "server_error", "ok"]
    assert mix_sleeps == [pytest.approx(0.05)]
    assert router_mix.circuit_breaker.is_open("rpm-primary") is False

    # Part 4: When RPM wait fits inside call_deadline_s, router sleeps and clamps attempt timeout!
    now_wait = 3_000.0
    wait_sleeps: list[float] = []

    def wait_clock() -> float:
        return now_wait

    async def wait_sleep(seconds: float) -> None:
        nonlocal now_wait
        wait_sleeps.append(seconds)
        now_wait += seconds

    wait_limiter = KeyedRpmLimiter(30.0, burst=1, clock=wait_clock, sleep_fn=wait_sleep)
    # 30 RPM -> 2.0s per token. Burn initial token; next call needs 2.0s < 5.0s deadline.
    await wait_limiter.acquire(api_key_fingerprint(secret_a))
    fake_wait = FakeLLM(responses={"rpm-primary": [_ok_outcome("waited-and-succeeded")]})
    router_wait = LLMRouter(
        RouterConfig(chains={"canary": [target_a]}, call_deadline_s=5.0),
        fake_wait,
        clock=wait_clock,
        sleep_fn=wait_sleep,
        rpm_limiter=wait_limiter,
    )
    res_wait = await router_wait.complete_structured(
        role="canary",
        messages=[{"role": "user", "content": "wait fits"}],
        response_model=_Reply,
        budget_key="src_rpm_wait_fits",
        call_deadline_s=5.0,
    )
    assert res_wait.parsed == _Reply(answer="waited-and-succeeded")
    assert wait_sleeps == [pytest.approx(2.0)]
    # Attempt timeout MUST be clamped to remaining deadline AFTER the 2.0s RPM wait (5 - 2 = 3s).
    assert fake_wait.invocations[0].timeout_s == pytest.approx(3.0)

    # Part 5: Self-correction retry on the same target also honors rpm_limiter; when the
    # follow-up token wait exceeds the remaining deadline, it aborts without tripping CB and
    # fails over to secondary target with a distinct API key.
    now_sc = 4_000.0
    sc_sleeps: list[float] = []

    def sc_clock() -> float:
        return now_sc

    async def sc_sleep(seconds: float) -> None:
        nonlocal now_sc
        sc_sleeps.append(seconds)
        now_sc += seconds

    sc_limiter = KeyedRpmLimiter(6.0, burst=1, clock=sc_clock, sleep_fn=sc_sleep)
    fake_sc = FakeLLM(
        responses={
            "rpm-primary": [
                RawLLMOutcome(
                    text="not valid json",
                    finish_reason="stop",
                    prompt_tokens=20,
                    completion_tokens=10,
                    total_tokens=30,
                ),
                _ok_outcome("self-correction-unreachable"),
            ],
            "rpm-secondary": [_ok_outcome("secondary-after-sc-rpm-abort")],
        }
    )
    router_sc = LLMRouter(
        RouterConfig(
            chains={"repairer": [target_a, target_b]},
            max_self_corrections_per_call=1,
            call_deadline_s=2.0,
        ),
        fake_sc,
        clock=sc_clock,
        sleep_fn=sc_sleep,
        rpm_limiter=sc_limiter,
    )
    res_sc = await router_sc.complete_structured(
        role="repairer",
        messages=[{"role": "user", "content": "self-correction rpm check"}],
        response_model=_Reply,
        budget_key="src_rpm_sc",
        call_deadline_s=2.0,
    )
    assert res_sc.parsed == _Reply(answer="secondary-after-sc-rpm-abort")
    assert res_sc.target_name == "rpm-secondary"
    assert [a.status for a in res_sc.attempts] == [
        "validation_error",
        "rate_limited_local",
        "ok",
    ]
    assert len(fake_sc.invocations_for("rpm-primary")) == 1
    assert len(fake_sc.invocations_for("rpm-secondary")) == 1
    assert sc_sleeps == []
    assert router_sc.circuit_breaker.is_open("rpm-primary") is False
