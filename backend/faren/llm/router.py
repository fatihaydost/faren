"""Zero-LangChain LLMRouter engine, transport protocol, and error taxonomy (ADR-002, C5)."""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from faren.errors import ModelCorrectableError
from faren.llm.budget_store import InMemoryTokenBudgetStore, TokenBudgetStore
from faren.llm.guards import (
    CircuitBreaker,
    TokenBudgetTracker,
    estimate_messages_tokens,
    extract_json_payload,
    is_truncated_reason,
    normalize_finish_reason,
)
from faren.llm.model_config import assert_target_billing_allowed
from faren.llm.models import (
    AttemptRecord,
    AttemptStatus,
    LLMChainExhaustedError,
    LLMTruncationError,
    ModelTarget,
    RoleName,
    RouterConfig,
    RouterResult,
)
from faren.llm.rate_limit import (
    KeyedRpmLimiter,
    LocalRpmLimitError,
    api_key_fingerprint,
)

_PERMANENT_CLIENT_ERROR_CODES: frozenset[int] = frozenset({401, 402, 404})
DEFAULT_TELEMETRY_MAXLEN: int = 1000


def _reject_bool(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Boolean value is not allowed for numeric field")
    return value


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    return value


def _require_positive_finite(value: float, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0.0:
        raise ValueError(f"{field_name} must be finite and > 0")
    return numeric


def _require_non_negative_finite(value: float, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0.0:
        raise ValueError(f"{field_name} must be finite and >= 0")
    return numeric


def _require_int_at_least(value: int, minimum: int, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer")
    if value < minimum:
        raise ValueError(f"{field_name} must be >= {minimum}")
    return value


class RawLLMOutcome(BaseModel):
    """Normalized single-attempt output returned by an ``LLMTransport`` implementation."""

    model_config = ConfigDict(extra="forbid")

    text: str = ""
    finish_reason: str | None = None
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(default=0, ge=0)
    provider_error: str | None = None

    @field_validator(
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "reasoning_tokens",
        mode="before",
    )
    @classmethod
    def _validate_non_bool_ints(cls, value: Any) -> Any:
        return _reject_bool(value)


class TransportError(Exception):
    """Base exception raised by ``LLMTransport`` implementations on wire/provider failures."""

    def __init__(
        self,
        message: str = "LLM transport error",
        *,
        status_code: int | None = None,
    ) -> None:
        self._status_code: int | None = status_code
        super().__init__(message)

    @property
    def status_code(self) -> int | None:
        """Return associated HTTP status code if available."""
        return self._status_code


class TransportStatusError(TransportError):
    """Raised when an upstream LLM endpoint returns a non-2xx HTTP status code."""

    def __init__(
        self,
        status_code: int,
        message: str | None = None,
        *,
        retry_after_s: float | None = None,
    ) -> None:
        if isinstance(status_code, bool) or not isinstance(status_code, int):
            raise ValueError("status_code must be an integer")
        if not (100 <= status_code <= 599):
            raise ValueError(f"status_code must be between 100 and 599, got {status_code}")
        if retry_after_s is not None:
            retry_after_s = _require_non_negative_finite(retry_after_s, "retry_after_s")
        self._http_status: int = status_code
        self.retry_after_s: float | None = retry_after_s
        detail = message or f"LLM endpoint returned HTTP {status_code}"
        super().__init__(detail, status_code=status_code)

    @property
    def status_code(self) -> int:
        """Return the concrete HTTP status code."""
        return self._http_status


class TransportRateLimitError(TransportStatusError):
    """Raised when an upstream LLM endpoint responds with HTTP 429 Too Many Requests."""

    def __init__(
        self,
        message: str = "Rate limited by upstream LLM provider (HTTP 429)",
        *,
        status_code: int = 429,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(status_code, message, retry_after_s=retry_after_s)


class TransportTimeoutError(TransportError):
    """Raised when an LLM transport invocation exceeds its timeout."""

    def __init__(self, message: str = "LLM transport request timed out") -> None:
        super().__init__(message, status_code=None)


class TransportConnectionError(TransportError):
    """Raised when an LLM transport fails to establish or maintain a network connection."""

    def __init__(self, message: str = "LLM transport connection error") -> None:
        super().__init__(message, status_code=None)


class TransportProviderError(TransportError):
    """Raised on gateway HTTP 200 error payloads or empty choices (ADR-002 R2)."""

    def __init__(
        self,
        message: str = "Upstream provider returned an error payload or empty choices",
        *,
        status_code: int | None = 200,
    ) -> None:
        super().__init__(message, status_code=status_code)


@runtime_checkable
class LLMTransport(Protocol):
    """Async single-shot completion boundary invoked by ``LLMRouter`` (no internal retries)."""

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
        """Invoke ``target`` once and return a ``RawLLMOutcome`` or raise a ``TransportError``."""
        ...


def _resolve_total_tokens(outcome: RawLLMOutcome) -> int:
    if outcome.total_tokens > 0:
        return outcome.total_tokens
    return outcome.prompt_tokens + outcome.completion_tokens


def _valid_http_status(code: int | None) -> int | None:
    if code is not None and 100 <= code <= 599:
        return code
    return None


def _build_response_format(
    target: ModelTarget,
    response_model: type[BaseModel],
) -> dict[str, Any] | None:
    if target.uses_fenced_fallback:
        return None
    if target.response_format_mode == "json_schema":
        return {
            "type": "json_schema",
            "json_schema": {
                "name": response_model.__name__,
                "schema": response_model.model_json_schema(),
                "strict": True,
            },
        }
    return {"type": "json_object"}


def _prepare_messages_for_target(
    messages: list[dict[str, str]],
    target: ModelTarget,
    response_model: type[BaseModel],
) -> list[dict[str, str]]:
    copied = [dict(msg) for msg in messages]
    if not target.uses_fenced_fallback:
        return copied

    schema_json = json.dumps(
        response_model.model_json_schema(),
        ensure_ascii=False,
        sort_keys=True,
    )
    instruction = (
        "Respond with a single valid JSON object inside a ```json ... ``` fenced block "
        "that strictly conforms to this JSON Schema (no extra keys):\n"
        f"{schema_json}"
    )
    if copied and copied[0].get("role") == "system":
        existing = copied[0].get("content", "")
        copied[0]["content"] = f"{existing}\n\n{instruction}" if existing else instruction
    else:
        copied.insert(0, {"role": "system", "content": instruction})
    return copied


def _build_self_correction_feedback(exc: Exception) -> str:
    return (
        f"Your previous response failed validation ({type(exc).__name__}: {exc}). "
        "Correct the error and return ONLY a valid JSON object matching the required schema."
    )


def _classify_transport_error(
    exc: TransportError,
) -> tuple[AttemptStatus, int | None, bool, float | None]:
    if isinstance(exc, TransportRateLimitError):
        return ("rate_limited", _valid_http_status(exc.status_code), False, exc.retry_after_s)
    if isinstance(exc, TransportStatusError):
        code = exc.status_code
        if code == 429:
            return ("rate_limited", 429, False, exc.retry_after_s)
        if code in _PERMANENT_CLIENT_ERROR_CODES:
            return ("client_error", code, True, None)
        if code >= 500:
            return ("server_error", code, False, None)
        if 400 <= code < 500:
            return ("client_error", code, False, None)
        return ("provider_error", code, False, None)
    if isinstance(exc, TransportTimeoutError):
        return ("timeout", None, False, None)
    if isinstance(exc, TransportConnectionError):
        return ("connection_error", None, False, None)
    if isinstance(exc, TransportProviderError):
        return ("provider_error", _valid_http_status(exc.status_code), False, None)
    return ("provider_error", _valid_http_status(exc.status_code), False, None)


def _is_target_eligible_for_pass2(
    target_name: str,
    *,
    permanent_failed_targets: set[str],
    circuit_breaker: CircuitBreaker,
    pass1_rate_limit_retry_at: dict[str, float | None],
    pass1_local_rpm_denied: set[str],
    deadline: float,
) -> bool:
    if target_name in permanent_failed_targets:
        return False
    if target_name in pass1_local_rpm_denied:
        return False
    if circuit_breaker.is_open(target_name):
        return False
    if target_name in pass1_rate_limit_retry_at:
        retry_at = pass1_rate_limit_retry_at[target_name]
        if retry_at is None or retry_at >= deadline:
            return False
    return True


async def _finalize_reservation(
    store: TokenBudgetStore,
    reservation_id: str,
    *,
    entered_network: bool,
    provider_usage_tokens: int | None,
    estimated_prompt_tokens: int,
) -> None:
    if not entered_network:
        await store.release(reservation_id)
    elif provider_usage_tokens is not None:
        await store.settle(reservation_id, provider_usage_tokens)
    else:
        await store.settle(reservation_id, estimated_prompt_tokens)


class LLMRouter:
    """Thin, zero-LangChain structured completion router with failover, CB, and budget guards."""

    def __init__(
        self,
        config: RouterConfig,
        transport: LLMTransport,
        budget_tracker: TokenBudgetTracker | None = None,
        clock: Callable[[], float] | None = None,
        *,
        budget_store: TokenBudgetStore | None = None,
        global_daily_token_budget: int | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
        rpm_limiter: KeyedRpmLimiter | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        if budget_tracker is not None and budget_store is not None:
            raise ValueError(
                "Cannot pass both budget_tracker and budget_store to LLMRouter; supply at most one"
            )
        if global_daily_token_budget is not None:
            global_daily_token_budget = _require_int_at_least(
                global_daily_token_budget,
                0,
                "global_daily_token_budget",
            )

        for chain in config.chains.values():
            for target in chain:
                assert_target_billing_allowed(target, env=env)

        self._config: RouterConfig = config
        self._transport: LLMTransport = transport
        self._env: Mapping[str, str] | None = env
        self._clock: Callable[[], float] = clock or time.monotonic
        if budget_store is not None:
            self._budget_store: TokenBudgetStore = budget_store
        elif budget_tracker is not None:
            self._budget_store = InMemoryTokenBudgetStore(tracker=budget_tracker)
        else:
            self._budget_store = InMemoryTokenBudgetStore()
        self._global_daily_token_budget: int | None = global_daily_token_budget
        self._circuit_breaker: CircuitBreaker = circuit_breaker or CircuitBreaker(
            config.circuit_breaker,
            clock=self._clock,
        )
        self._sleep: Callable[[float], Awaitable[None]] = sleep_fn or asyncio.sleep
        self._rpm_limiter: KeyedRpmLimiter | None = rpm_limiter
        self._telemetry: deque[AttemptRecord] = deque(maxlen=DEFAULT_TELEMETRY_MAXLEN)

    @property
    def config(self) -> RouterConfig:
        """Return router configuration."""
        return self._config

    @property
    def budget_store(self) -> TokenBudgetStore:
        """Return the unified async reserve-then-settle token budget store."""
        return self._budget_store

    @property
    def budget_tracker(self) -> TokenBudgetTracker | None:
        """Return the backing in-memory ``TokenBudgetTracker`` if configured, else ``None``."""
        if isinstance(self._budget_store, InMemoryTokenBudgetStore):
            return self._budget_store.tracker
        return None

    @property
    def global_daily_token_budget(self) -> int | None:
        """Return the optional global daily UTC token cap across all sources."""
        return self._global_daily_token_budget

    @property
    def circuit_breaker(self) -> CircuitBreaker:
        """Return the per-target circuit breaker."""
        return self._circuit_breaker

    @property
    def rpm_limiter(self) -> KeyedRpmLimiter | None:
        """Return the optional per-API-key RPM token bucket limiter."""
        return self._rpm_limiter

    @property
    def telemetry(self) -> list[AttemptRecord]:
        """Return a snapshot list of every attempt recorded across router calls."""
        return list(self._telemetry)

    async def complete_structured[T: BaseModel](
        self,
        *,
        role: RoleName,
        messages: list[dict[str, str]],
        response_model: type[T],
        budget_key: str,
        daily_token_budget: int | None = None,
        max_tokens: int | None = None,
        temperature: float = 0.0,
        validator: Callable[[T], Awaitable[Any]] | None = None,
        allow_self_correction: bool = True,
        max_total_attempts: int | None = None,
        call_deadline_s: float | None = None,
    ) -> RouterResult[T]:
        """Execute a structured completion across ``role``'s failover chain (ADR-002 R1/R2/R5)."""
        _require_non_blank(budget_key, "budget_key")
        temperature = _require_non_negative_finite(temperature, "temperature")
        if max_tokens is not None:
            max_tokens = _require_int_at_least(max_tokens, 1, "max_tokens")
        if daily_token_budget is not None:
            daily_token_budget = _require_int_at_least(
                daily_token_budget,
                0,
                "daily_token_budget",
            )
        if max_total_attempts is not None:
            max_total_attempts = _require_int_at_least(
                max_total_attempts,
                1,
                "max_total_attempts",
            )

        effective_deadline_s = (
            _require_positive_finite(call_deadline_s, "call_deadline_s")
            if call_deadline_s is not None
            else self._config.call_deadline_s
        )

        chain = self._config.chains.get(role, [])
        if not chain:
            raise LLMChainExhaustedError(
                role,
                [],
                f"No model targets configured for role {role!r}",
            )

        # Enforce paid-model billing guard at invoke time before touching RPM/budget/network (R7d).
        for target in chain:
            assert_target_billing_allowed(target, env=self._env)

        chain_len = len(chain)
        hard_cap = min(max_total_attempts or chain_len * 2, chain_len * 2)
        base_messages = [dict(msg) for msg in messages]

        call_start = self._clock()
        deadline = call_start + effective_deadline_s

        attempts: list[AttemptRecord] = []
        network_attempts = 0
        self_corrections_used = 0
        last_error: str | Exception | None = None
        pass1_rate_limit_retry_at: dict[str, float | None] = {}
        pass1_local_rpm_denied: set[str] = set()
        permanent_failed_targets: set[str] = set()
        deadline_exceeded = False

        for pass_idx in range(2):
            if network_attempts >= hard_cap or deadline_exceeded:
                break

            if pass_idx == 1:
                remaining = deadline - self._clock()
                if remaining <= 0.0:
                    last_error = f"Call deadline of {effective_deadline_s:.3f}s exceeded"
                    deadline_exceeded = True
                    break

                any_eligible = any(
                    _is_target_eligible_for_pass2(
                        target.name,
                        permanent_failed_targets=permanent_failed_targets,
                        circuit_breaker=self._circuit_breaker,
                        pass1_rate_limit_retry_at=pass1_rate_limit_retry_at,
                        pass1_local_rpm_denied=pass1_local_rpm_denied,
                        deadline=deadline,
                    )
                    for target in chain
                )
                if not any_eligible:
                    break

                if self._config.pass_backoff_s > 0.0:
                    await self._sleep(min(self._config.pass_backoff_s, remaining))
                    if deadline - self._clock() <= 0.0:
                        last_error = f"Call deadline of {effective_deadline_s:.3f}s exceeded"
                        deadline_exceeded = True
                        break

            for target in chain:
                if network_attempts >= hard_cap or deadline_exceeded:
                    break

                if pass_idx == 1:
                    if target.name in permanent_failed_targets:
                        continue
                    if target.name in pass1_local_rpm_denied:
                        continue
                    if self._circuit_breaker.is_open(target.name):
                        continue
                    if target.name in pass1_rate_limit_retry_at:
                        retry_at = pass1_rate_limit_retry_at[target.name]
                        if retry_at is None or retry_at >= deadline:
                            continue
                        now = self._clock()
                        if now >= deadline:
                            last_error = f"Call deadline of {effective_deadline_s:.3f}s exceeded"
                            deadline_exceeded = True
                            break
                        wait_s = max(0.0, retry_at - now)
                        if wait_s > 0.0:
                            await self._sleep(wait_s)
                            if deadline - self._clock() <= 0.0:
                                last_error = (
                                    f"Call deadline of {effective_deadline_s:.3f}s exceeded"
                                )
                                deadline_exceeded = True
                                break
                elif self._circuit_breaker.is_open(target.name):
                    cooldown_left = self._circuit_breaker.remaining_cooldown(target.name)
                    skip_record = AttemptRecord(
                        role=role,
                        budget_key=budget_key,
                        target_name=target.name,
                        provider=target.provider,
                        model=target.model,
                        attempt_number=len(attempts) + 1,
                        status="circuit_open",
                        used_fenced_fallback=target.uses_fenced_fallback,
                        error_type="CircuitOpenError",
                        error_message=(
                            f"Circuit breaker open for target {target.name!r} "
                            f"({cooldown_left:.1f}s remaining)"
                        ),
                    )
                    attempts.append(skip_record)
                    self._telemetry.append(skip_record)
                    last_error = skip_record.error_message
                    continue

                target_messages = [dict(msg) for msg in base_messages]
                effective_max_tokens = max_tokens if max_tokens is not None else target.max_tokens
                use_fenced = target.uses_fenced_fallback
                response_format = _build_response_format(target, response_model)

                while network_attempts < hard_cap:
                    # Re-check billing guard right before RPM/budget/transport (R7d).
                    assert_target_billing_allowed(target, env=self._env)

                    remaining = deadline - self._clock()
                    if remaining <= 0.0:
                        last_error = f"Call deadline of {effective_deadline_s:.3f}s exceeded"
                        deadline_exceeded = True
                        break

                    # Acquire local per-API-key RPM token BEFORE budget reservation and network
                    # invoke so deadline-rejected attempts never reserve budget or trip CB (b2).
                    if self._rpm_limiter is not None:
                        key_fp = api_key_fingerprint(target.api_key.get_secret_value())
                        try:
                            await self._rpm_limiter.acquire(key_fp, deadline=deadline)
                        except LocalRpmLimitError as rpm_exc:
                            rpm_record = AttemptRecord(
                                role=role,
                                budget_key=budget_key,
                                target_name=target.name,
                                provider=target.provider,
                                model=target.model,
                                attempt_number=len(attempts) + 1,
                                status="rate_limited_local",
                                used_fenced_fallback=use_fenced,
                                error_type=type(rpm_exc).__name__,
                                error_message=str(rpm_exc),
                            )
                            attempts.append(rpm_record)
                            self._telemetry.append(rpm_record)
                            last_error = rpm_exc
                            if pass_idx == 0:
                                pass1_local_rpm_denied.add(target.name)
                            break

                        remaining = deadline - self._clock()
                        if remaining <= 0.0:
                            last_error = f"Call deadline of {effective_deadline_s:.3f}s exceeded"
                            deadline_exceeded = True
                            break

                    request_messages = _prepare_messages_for_target(
                        target_messages,
                        target,
                        response_model,
                    )

                    # Reserve before network invoke; BudgetExceededError propagates directly (R5).
                    reservation_id: str | None = None
                    estimated_prompt_tokens = estimate_messages_tokens(request_messages)
                    if (
                        daily_token_budget is not None
                        or self._global_daily_token_budget is not None
                    ):
                        estimated_tokens = estimated_prompt_tokens + effective_max_tokens
                        reservation_id = await self._budget_store.reserve(
                            budget_key,
                            estimated_tokens,
                            source_daily_limit=daily_token_budget,
                            global_daily_limit=self._global_daily_token_budget,
                        )

                    entered_network = False
                    actual_tokens = 0
                    provider_usage_tokens: int | None = None
                    outcome: RawLLMOutcome | None = None
                    transport_exc: TransportError | None = None
                    attempt_start = 0.0
                    attempt_timeout_s = target.timeout_s

                    try:
                        attempt_start = self._clock()
                        remaining = deadline - attempt_start
                        if remaining <= 0.0:
                            last_error = f"Call deadline of {effective_deadline_s:.3f}s exceeded"
                            deadline_exceeded = True
                            break

                        attempt_timeout_s = min(target.timeout_s, remaining)
                        network_attempts += 1
                        entered_network = True
                        async with asyncio.timeout(attempt_timeout_s):
                            outcome = await self._transport.invoke(
                                target,
                                request_messages,
                                max_tokens=effective_max_tokens,
                                temperature=temperature,
                                timeout_s=attempt_timeout_s,
                                response_format=response_format,
                            )
                        resolved_tokens = _resolve_total_tokens(outcome)
                        actual_tokens = resolved_tokens
                        if resolved_tokens > 0:
                            provider_usage_tokens = resolved_tokens
                    except TimeoutError:
                        transport_exc = TransportTimeoutError(
                            f"LLM target {target.name!r} timed out after {attempt_timeout_s:.3f}s"
                        )
                    except TransportError as exc:
                        transport_exc = exc
                    finally:
                        if reservation_id is not None:
                            await asyncio.shield(
                                _finalize_reservation(
                                    self._budget_store,
                                    reservation_id,
                                    entered_network=entered_network,
                                    provider_usage_tokens=provider_usage_tokens,
                                    estimated_prompt_tokens=estimated_prompt_tokens,
                                )
                            )

                    attempt_end = self._clock()
                    latency_ms = max(0.0, (attempt_end - attempt_start) * 1000.0)

                    if transport_exc is not None:
                        status, http_status, open_now, retry_after_s = _classify_transport_error(
                            transport_exc
                        )
                        err_record = AttemptRecord(
                            role=role,
                            budget_key=budget_key,
                            target_name=target.name,
                            provider=target.provider,
                            model=target.model,
                            attempt_number=len(attempts) + 1,
                            status=status,
                            latency_ms=latency_ms,
                            http_status=http_status,
                            used_fenced_fallback=use_fenced,
                            error_type=type(transport_exc).__name__,
                            error_message=str(transport_exc),
                        )
                        attempts.append(err_record)
                        self._telemetry.append(err_record)
                        last_error = transport_exc
                        if open_now:
                            self._circuit_breaker.open_immediately(target.name)
                            permanent_failed_targets.add(target.name)
                        else:
                            self._circuit_breaker.record_failure(target.name)
                        if status == "rate_limited" and pass_idx == 0:
                            pass1_rate_limit_retry_at[target.name] = (
                                attempt_end + retry_after_s if retry_after_s is not None else None
                            )
                        break

                    assert outcome is not None
                    normalized_finish = normalize_finish_reason(outcome.finish_reason)

                    # ADR-002 R2: HTTP 200 provider_error payload / empty choices.
                    if outcome.provider_error is not None:
                        err_msg = outcome.provider_error or "Provider returned an error payload"
                        provider_exc = TransportProviderError(err_msg, status_code=200)
                        provider_record = AttemptRecord(
                            role=role,
                            budget_key=budget_key,
                            target_name=target.name,
                            provider=target.provider,
                            model=target.model,
                            attempt_number=len(attempts) + 1,
                            status="provider_error",
                            latency_ms=latency_ms,
                            prompt_tokens=outcome.prompt_tokens,
                            completion_tokens=outcome.completion_tokens,
                            total_tokens=actual_tokens,
                            reasoning_tokens=outcome.reasoning_tokens,
                            finish_reason=normalized_finish,
                            http_status=200,
                            used_fenced_fallback=use_fenced,
                            error_type=type(provider_exc).__name__,
                            error_message=err_msg,
                        )
                        attempts.append(provider_record)
                        self._telemetry.append(provider_record)
                        last_error = provider_exc
                        self._circuit_breaker.record_failure(target.name)
                        break

                    # Explicit truncation check BEFORE JSON extraction or validator (ADR-002).
                    if is_truncated_reason(outcome.finish_reason):
                        trunc_msg = (
                            f"Response from {target.name!r} truncated "
                            f"(finish_reason={outcome.finish_reason!r}, "
                            f"completion_tokens={outcome.completion_tokens})"
                        )
                        trunc_record = AttemptRecord(
                            role=role,
                            budget_key=budget_key,
                            target_name=target.name,
                            provider=target.provider,
                            model=target.model,
                            attempt_number=len(attempts) + 1,
                            status="truncated",
                            latency_ms=latency_ms,
                            prompt_tokens=outcome.prompt_tokens,
                            completion_tokens=outcome.completion_tokens,
                            total_tokens=actual_tokens,
                            reasoning_tokens=outcome.reasoning_tokens,
                            finish_reason=normalized_finish,
                            http_status=200,
                            used_fenced_fallback=use_fenced,
                            error_type="LLMTruncationError",
                            error_message=trunc_msg,
                        )
                        attempts.append(trunc_record)
                        self._telemetry.append(trunc_record)
                        last_error = LLMTruncationError(
                            trunc_msg,
                            target_name=target.name,
                            finish_reason=normalized_finish,
                            completion_tokens=outcome.completion_tokens,
                            attempts=attempts,
                        )
                        break

                    # Narrow self-correction boundary (ADR-002 R1, C5): ONLY ModelCorrectableError
                    # and ValidationError trigger feedback; infrastructure errors propagate.
                    try:
                        json_payload = extract_json_payload(outcome.text)
                        parsed: T = response_model.model_validate_json(json_payload)
                        validator_result: Any = None
                        if validator is not None:
                            remaining_after_invoke = deadline - self._clock()
                            if remaining_after_invoke <= 0.0:
                                raise TimeoutError(
                                    f"Call deadline of {effective_deadline_s:.3f}s exceeded "
                                    "before async validator execution"
                                )
                            async with asyncio.timeout(remaining_after_invoke):
                                validator_result = await validator(parsed)
                    except (ModelCorrectableError, ValidationError) as exc:
                        val_record = AttemptRecord(
                            role=role,
                            budget_key=budget_key,
                            target_name=target.name,
                            provider=target.provider,
                            model=target.model,
                            attempt_number=len(attempts) + 1,
                            status="validation_error",
                            latency_ms=latency_ms,
                            prompt_tokens=outcome.prompt_tokens,
                            completion_tokens=outcome.completion_tokens,
                            total_tokens=actual_tokens,
                            reasoning_tokens=outcome.reasoning_tokens,
                            finish_reason=normalized_finish,
                            http_status=200,
                            used_fenced_fallback=use_fenced,
                            error_type=type(exc).__name__,
                            error_message=str(exc),
                        )
                        attempts.append(val_record)
                        self._telemetry.append(val_record)
                        last_error = exc
                        can_retry = (
                            allow_self_correction
                            and self_corrections_used < self._config.max_self_corrections_per_call
                            and network_attempts < hard_cap
                        )
                        if can_retry:
                            self_corrections_used += 1
                            target_messages = [
                                *target_messages,
                                {"role": "assistant", "content": outcome.text},
                                {"role": "user", "content": _build_self_correction_feedback(exc)},
                            ]
                            continue
                        break

                    ok_record = AttemptRecord(
                        role=role,
                        budget_key=budget_key,
                        target_name=target.name,
                        provider=target.provider,
                        model=target.model,
                        attempt_number=len(attempts) + 1,
                        status="ok",
                        latency_ms=latency_ms,
                        prompt_tokens=outcome.prompt_tokens,
                        completion_tokens=outcome.completion_tokens,
                        total_tokens=actual_tokens,
                        reasoning_tokens=outcome.reasoning_tokens,
                        finish_reason=normalized_finish,
                        http_status=200,
                        used_fenced_fallback=use_fenced,
                    )
                    attempts.append(ok_record)
                    self._telemetry.append(ok_record)
                    self._circuit_breaker.record_success(target.name)

                    total_latency_ms = max(0.0, (self._clock() - call_start) * 1000.0)
                    return RouterResult[T](
                        parsed=parsed,
                        raw_text=outcome.text,
                        role=role,
                        budget_key=budget_key,
                        target_name=target.name,
                        provider=target.provider,
                        model=target.model,
                        attempts=attempts,
                        used_fenced_fallback=use_fenced,
                        prompt_tokens=sum(a.prompt_tokens for a in attempts),
                        completion_tokens=sum(a.completion_tokens for a in attempts),
                        total_tokens=sum(a.total_tokens for a in attempts),
                        reasoning_tokens=sum(a.reasoning_tokens for a in attempts),
                        total_latency_ms=total_latency_ms,
                        validator_result=validator_result,
                    )

        raise LLMChainExhaustedError(role, attempts, last_error)


__all__ = [
    "LLMRouter",
    "LLMTransport",
    "RawLLMOutcome",
    "TransportConnectionError",
    "TransportError",
    "TransportProviderError",
    "TransportRateLimitError",
    "TransportStatusError",
    "TransportTimeoutError",
]
