"""OpenAI-compatible / OpenRouter async transport built on openai>=3 (ADR-002 §2.4.1, B-R3)."""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from types import TracebackType
from typing import Any, Self, cast

import httpx
import openai
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletion

from faren.llm.guards import is_truncated_reason, normalize_finish_reason
from faren.llm.models import ModelTarget
from faren.llm.redaction import redact_secrets
from faren.llm.router import (
    RawLLMOutcome,
    TransportConnectionError,
    TransportProviderError,
    TransportRateLimitError,
    TransportStatusError,
    TransportTimeoutError,
)

DEFAULT_OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"


def _load_httpx2_exception_types() -> tuple[
    tuple[type[Exception], ...],
    tuple[type[Exception], ...],
]:
    """Conditionally load ``httpx2`` timeout/transport exceptions when installed (B-R3)."""
    try:
        import httpx2
    except ImportError:
        return (), ()

    timeout_types: list[type[Exception]] = []
    connection_types: list[type[Exception]] = []

    timeout_cls = getattr(httpx2, "TimeoutException", None)
    if isinstance(timeout_cls, type) and issubclass(timeout_cls, Exception):
        timeout_types.append(timeout_cls)

    transport_cls = getattr(httpx2, "TransportError", None)
    if isinstance(transport_cls, type) and issubclass(transport_cls, Exception):
        connection_types.append(transport_cls)

    return tuple(timeout_types), tuple(connection_types)


def _build_timeout_exceptions(
    extra_types: tuple[type[Exception], ...],
) -> tuple[type[Exception], ...]:
    """Build the timeout exception tuple spanning openai, httpx, stdlib, and optional httpx2."""
    return (
        openai.APITimeoutError,
        httpx.TimeoutException,
        TimeoutError,
        *extra_types,
    )


def _build_connection_exceptions(
    extra_types: tuple[type[Exception], ...],
) -> tuple[type[Exception], ...]:
    """Build connection/transport exception tuple across openai, httpx, and optional httpx2."""
    return (
        openai.APIConnectionError,
        httpx.TransportError,
        *extra_types,
    )


_HTTPX2_TIMEOUT_TYPES, _HTTPX2_CONNECTION_TYPES = _load_httpx2_exception_types()
_TIMEOUT_EXCEPTIONS: tuple[type[Exception], ...] = _build_timeout_exceptions(_HTTPX2_TIMEOUT_TYPES)
_CONNECTION_EXCEPTIONS: tuple[type[Exception], ...] = _build_connection_exceptions(
    _HTTPX2_CONNECTION_TYPES
)


def _validate_timeout_s(timeout_s: float) -> float:
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
        raise ValueError("timeout_s must be a positive finite float")
    numeric = float(timeout_s)
    if not math.isfinite(numeric) or numeric <= 0.0:
        raise ValueError("timeout_s must be finite and > 0")
    return numeric


def _non_negative_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


def _extract_usage_metrics(completion: ChatCompletion) -> tuple[int, int, int, int]:
    usage = completion.usage
    if usage is None:
        return 0, 0, 0, 0

    prompt_tokens = _non_negative_int(usage.prompt_tokens)
    completion_tokens = _non_negative_int(usage.completion_tokens)
    total_tokens = _non_negative_int(usage.total_tokens)
    if total_tokens == 0 and (prompt_tokens > 0 or completion_tokens > 0):
        total_tokens = prompt_tokens + completion_tokens

    reasoning_tokens = 0
    details = usage.completion_tokens_details
    if details is not None and details.reasoning_tokens is not None:
        reasoning_tokens = _non_negative_int(details.reasoning_tokens)
    else:
        usage_extra = usage.model_extra or {}
        if "reasoning_tokens" in usage_extra:
            reasoning_tokens = _non_negative_int(usage_extra.get("reasoning_tokens"))
        elif details is not None and details.model_extra:
            reasoning_tokens = _non_negative_int(details.model_extra.get("reasoning_tokens"))

    return prompt_tokens, completion_tokens, total_tokens, reasoning_tokens


def _extract_provider_error(completion: ChatCompletion) -> str | None:
    model_extra = completion.model_extra or {}
    raw_error: Any = model_extra.get("error")
    if raw_error is None:
        raw_error = getattr(completion, "error", None)
    if raw_error is None:
        return None

    if isinstance(raw_error, Mapping):
        message = raw_error.get("message")
        code = raw_error.get("code")
        err_type = raw_error.get("type")
        parts: list[str] = []
        if code is not None:
            parts.append(f"code={code}")
        if err_type:
            parts.append(f"type={err_type}")
        if message:
            parts.append(str(message))
        if parts:
            return "Upstream provider error (" + ", ".join(parts) + ")"
        return f"Upstream provider error: {dict(raw_error)}"

    text = str(raw_error).strip()
    return text or "Upstream provider returned an error payload"


def _resolve_finish_reason(completion: ChatCompletion, choice: Any) -> str | None:
    choice_extra: Mapping[str, Any] = getattr(choice, "model_extra", None) or {}
    top_extra: Mapping[str, Any] = completion.model_extra or {}

    choice_stop = choice_extra.get("stop_reason")
    top_stop = top_extra.get("stop_reason")
    native_finish = choice_extra.get("native_finish_reason")

    candidates: list[str | None] = [
        getattr(choice, "finish_reason", None),
        choice_stop if isinstance(choice_stop, str) else None,
        top_stop if isinstance(top_stop, str) else None,
        native_finish if isinstance(native_finish, str) else None,
    ]

    for candidate in candidates:
        if is_truncated_reason(candidate):
            return "length"

    for candidate in candidates:
        normalized = normalize_finish_reason(candidate)
        if normalized is not None:
            return normalized
    return None


def _extract_message_text(message: Any) -> str:
    content = getattr(message, "content", None)
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, Mapping):
                text_val = item.get("text")
                if isinstance(text_val, str):
                    parts.append(text_val)
            else:
                text_attr = getattr(item, "text", None)
                if isinstance(text_attr, str):
                    parts.append(text_attr)
        return "".join(parts)
    return str(content)


def _format_status_error(exc: openai.APIStatusError) -> str:
    message = str(exc).strip()
    if message:
        return message
    return f"LLM endpoint returned HTTP {exc.status_code}"


class OpenAICompatTransport:
    """Single-shot non-streaming async ``LLMTransport`` over ``openai.AsyncOpenAI`` (B-R3, b5)."""

    def __init__(self, *, default_headers: Mapping[str, str] | None = None) -> None:
        self._default_headers: dict[str, str] | None = (
            dict(default_headers) if default_headers is not None else None
        )
        self._clients: dict[tuple[str | None, str], AsyncOpenAI] = {}

    @staticmethod
    def _resolve_base_url(target: ModelTarget) -> str | None:
        if target.base_url is not None:
            return target.base_url
        if target.provider == "openrouter":
            return DEFAULT_OPENROUTER_BASE_URL
        if target.provider == "fake":
            raise ValueError(
                "OpenAICompatTransport requires an explicit base_url for provider='fake'"
            )
        return None

    def get_client(self, target: ModelTarget, *, timeout_s: float | None = None) -> AsyncOpenAI:
        """Return (and cache) an ``AsyncOpenAI`` client configured with ``max_retries=0``."""
        resolved_timeout = _validate_timeout_s(
            timeout_s if timeout_s is not None else target.timeout_s
        )
        base_url = self._resolve_base_url(target)
        raw_key = target.api_key.get_secret_value()
        key_digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
        cache_key = (base_url, key_digest)

        existing = self._clients.get(cache_key)
        if existing is not None:
            return existing

        # Always pass plain float timeout (never httpx.Timeout) and max_retries=0 (ADR-002 §2.4.1).
        # Pass raw_key explicitly (even "") so AsyncOpenAI never reads OPENAI_API_KEY from env.
        client = AsyncOpenAI(
            api_key=raw_key,
            base_url=base_url,
            max_retries=0,
            timeout=resolved_timeout,
            default_headers=self._default_headers,
            _enforce_credentials=bool(raw_key),
        )
        self._clients[cache_key] = client
        return client

    async def aclose(self) -> None:
        """Close all cached ``AsyncOpenAI`` HTTP clients cleanly."""
        clients = list(self._clients.values())
        self._clients.clear()
        first_error: Exception | None = None
        for client in clients:
            try:
                await client.close()
            except Exception as exc:
                if first_error is None:
                    first_error = exc
        if first_error is not None:
            raise first_error

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        _ = (exc_type, exc, tb)
        await self.aclose()

    def _extract_retry_after(self, exc: openai.APIStatusError) -> float | None:
        """Extract Retry-After delay seconds from a 429 response (wired to parser in Task 2)."""
        _ = exc
        return None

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
        """Invoke ``target`` once (non-streaming, ``max_retries=0``) and normalize the outcome."""
        request_timeout_s = _validate_timeout_s(timeout_s)
        raw_key = target.api_key.get_secret_value()
        secrets: tuple[str, ...] = (raw_key,) if raw_key else ()
        client = self.get_client(target, timeout_s=request_timeout_s)

        extra_body: dict[str, Any] | None = dict(target.extra_body) if target.extra_body else None
        has_default_auth = self._default_headers is not None and any(
            k.lower() == "authorization" for k in self._default_headers
        )
        create_kwargs: dict[str, Any] = {
            "model": target.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "timeout": request_timeout_s,
            "extra_body": extra_body,
        }
        if not raw_key and not has_default_auth:
            create_kwargs["extra_headers"] = {"Authorization": openai.omit}
        if response_format is not None:
            create_kwargs["response_format"] = response_format

        try:
            completion = cast(
                ChatCompletion,
                await client.chat.completions.create(**create_kwargs),
            )
        except openai.RateLimitError as exc:
            rate_limit_status: int = (
                exc.status_code
                if isinstance(exc.status_code, int) and 100 <= exc.status_code <= 599
                else 429
            )
            message = redact_secrets(_format_status_error(exc), secrets)
            retry_after_s = self._extract_retry_after(exc)
            raise TransportRateLimitError(
                message,
                status_code=rate_limit_status,
                retry_after_s=retry_after_s,
            ) from None
        except openai.APIStatusError as exc:
            status_code: int = exc.status_code
            message = redact_secrets(_format_status_error(exc), secrets)
            if status_code == 429:
                retry_after_s = self._extract_retry_after(exc)
                raise TransportRateLimitError(
                    message,
                    status_code=429,
                    retry_after_s=retry_after_s,
                ) from None
            raise TransportStatusError(status_code, message) from None
        except _TIMEOUT_EXCEPTIONS as exc:
            message = redact_secrets(f"LLM transport request timed out: {exc}", secrets)
            raise TransportTimeoutError(message) from None
        except _CONNECTION_EXCEPTIONS as exc:
            message = redact_secrets(f"LLM transport connection error: {exc}", secrets)
            raise TransportConnectionError(message) from None
        except openai.APIError as exc:
            raw_status = getattr(exc, "status_code", None)
            valid_status = (
                raw_status if isinstance(raw_status, int) and 100 <= raw_status <= 599 else None
            )
            message = redact_secrets(f"LLM API error: {exc}", secrets)
            raise TransportProviderError(message, status_code=valid_status) from None

        prompt_tokens, completion_tokens, total_tokens, reasoning_tokens = _extract_usage_metrics(
            completion
        )

        provider_error = _extract_provider_error(completion)
        if provider_error is not None:
            return RawLLMOutcome(
                text="",
                finish_reason=None,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                reasoning_tokens=reasoning_tokens,
                provider_error=redact_secrets(provider_error, secrets),
            )

        choices = completion.choices
        if not choices:
            return RawLLMOutcome(
                text="",
                finish_reason=None,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                reasoning_tokens=reasoning_tokens,
                provider_error="Upstream provider returned empty choices",
            )

        choice = choices[0]
        finish_reason = _resolve_finish_reason(completion, choice)
        message_obj = getattr(choice, "message", None)
        if message_obj is None:
            return RawLLMOutcome(
                text="",
                finish_reason=finish_reason,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                reasoning_tokens=reasoning_tokens,
                provider_error="Upstream provider returned choice without message",
            )

        text = _extract_message_text(message_obj)
        return RawLLMOutcome(
            text=text,
            finish_reason=finish_reason,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            reasoning_tokens=reasoning_tokens,
            provider_error=None,
        )


__all__ = [
    "DEFAULT_OPENROUTER_BASE_URL",
    "OpenAICompatTransport",
]
