"""Guards for LLMRouter: circuit breaker, reserve-then-settle budget, truncation, and JSON."""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from faren.llm.models import BudgetExceededError, CircuitBreakerConfig, LLMValidationError

_FINISH_REASON_ALIASES: dict[str, str] = {
    "length": "length",
    "max_tokens": "length",
    "model_length": "length",
    "max_output_tokens": "length",
    "stop": "stop",
    "end_turn": "stop",
    "stop_sequence": "stop",
    "tool_calls": "tool_calls",
    "tool_use": "tool_calls",
}

_FENCED_BLOCK_RE: re.Pattern[str] = re.compile(
    r"```([a-zA-Z0-9_-]*)[ \t]*\r?\n?(.*?)```",
    re.DOTALL,
)

_MAX_PROSE_SCAN_STARTS: int = 2_048


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    return value


def _require_int_not_bool(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an int (bool is not allowed)")
    return value


class _NonFiniteJSONError(ValueError):
    """Internal sentinel raised when a JSON payload contains NaN/Infinity constants."""


def _reject_non_finite_constant(token: str) -> Any:
    raise _NonFiniteJSONError(f"Non-standard JSON constant {token!r} is not allowed")


@dataclass
class _CircuitState:
    consecutive_failures: int = 0
    opened_until: float | None = None


class CircuitBreaker:
    """Per-target circuit breaker with immediate open on permanent 4xx and half-open probe."""

    def __init__(
        self,
        config: CircuitBreakerConfig | None = None,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._config: CircuitBreakerConfig = config or CircuitBreakerConfig()
        self._clock: Callable[[], float] = clock or time.monotonic
        self._states: dict[str, _CircuitState] = {}
        self._lock = threading.Lock()

    @property
    def config(self) -> CircuitBreakerConfig:
        """Return the immutable circuit breaker configuration."""
        return self._config

    def is_open(self, key: str) -> bool:
        """Return True while ``key`` is in open cooldown; clears expired cooldown for probing."""
        _require_non_blank(key, "key")
        with self._lock:
            state = self._states.get(key)
            if state is None or state.opened_until is None:
                return False
            if self._clock() < state.opened_until:
                return True
            # Cooldown elapsed: allow a half-open probe while retaining consecutive_failures
            # so a failing probe immediately re-opens the circuit.
            state.opened_until = None
            return False

    def remaining_cooldown(self, key: str) -> float:
        """Return remaining open cooldown in seconds (0.0 if closed or elapsed)."""
        _require_non_blank(key, "key")
        with self._lock:
            state = self._states.get(key)
            if state is None or state.opened_until is None:
                return 0.0
            remaining = state.opened_until - self._clock()
            if remaining <= 0.0:
                state.opened_until = None
                return 0.0
            return remaining

    def record_failure(self, key: str) -> bool:
        """Record a transient failure for ``key`` and return True if the circuit is now open."""
        _require_non_blank(key, "key")
        with self._lock:
            state = self._states.setdefault(key, _CircuitState())
            state.consecutive_failures += 1
            if state.consecutive_failures >= self._config.failure_threshold:
                state.opened_until = self._clock() + self._config.cooldown_seconds
                return True
            return False

    def open_immediately(self, key: str) -> None:
        """Open ``key`` immediately for ``cooldown_seconds`` (ADR-002 R2 permanent 401/402/404)."""
        _require_non_blank(key, "key")
        with self._lock:
            state = self._states.setdefault(key, _CircuitState())
            state.consecutive_failures = max(
                state.consecutive_failures,
                self._config.failure_threshold,
            )
            state.opened_until = self._clock() + self._config.cooldown_seconds

    def record_success(self, key: str) -> None:
        """Reset failure count and close the circuit for ``key`` after a successful call."""
        _require_non_blank(key, "key")
        with self._lock:
            self._states.pop(key, None)


class TokenBudgetTracker:
    """In-memory reserve-then-settle daily token budget guard keyed by ``budget_key`` (R5, C5)."""

    def __init__(self, *, today_fn: Callable[[], date | str] | None = None) -> None:
        self._today_fn: Callable[[], date | str] = today_fn or (lambda: datetime.now(UTC).date())
        self._used: dict[tuple[str, str], int] = {}
        self._reservations: dict[str, tuple[str, str, int]] = {}
        self._lock = threading.Lock()

    def _current_day(self) -> str:
        raw = self._today_fn()
        if isinstance(raw, datetime):
            return raw.date().isoformat()
        if isinstance(raw, date):
            return raw.isoformat()
        return _require_non_blank(str(raw), "day")

    def _reserved_for_locked(self, budget_key: str, day: str) -> int:
        return sum(
            estimated
            for res_key, res_day, estimated in self._reservations.values()
            if res_key == budget_key and res_day == day
        )

    def used_today(self, budget_key: str) -> int:
        """Return settled tokens consumed today for ``budget_key``."""
        _require_non_blank(budget_key, "budget_key")
        with self._lock:
            day = self._current_day()
            return self._used.get((budget_key, day), 0)

    def reserved_today(self, budget_key: str) -> int:
        """Return currently active unsettled reserved tokens today for ``budget_key``."""
        _require_non_blank(budget_key, "budget_key")
        with self._lock:
            day = self._current_day()
            return self._reserved_for_locked(budget_key, day)

    def reserve(self, budget_key: str, estimated_tokens: int, daily_limit: int) -> str:
        """Reserve ``estimated_tokens`` against ``daily_limit`` before calling a provider.

        Raises ``BudgetExceededError`` without mutating state if ``used + reserved >= daily_limit``
        or ``used + reserved + estimated_tokens > daily_limit``.
        """
        _require_non_blank(budget_key, "budget_key")
        est = _require_int_not_bool(estimated_tokens, "estimated_tokens")
        limit = _require_int_not_bool(daily_limit, "daily_limit")
        if est < 0:
            raise ValueError("estimated_tokens must be >= 0")
        if limit < 0:
            raise ValueError("daily_limit must be >= 0")

        with self._lock:
            day = self._current_day()
            used = self._used.get((budget_key, day), 0)
            reserved = self._reserved_for_locked(budget_key, day)
            if used + reserved >= limit or used + reserved + est > limit:
                raise BudgetExceededError(
                    budget_key,
                    used=used,
                    reserved=reserved,
                    requested=est,
                    daily_limit=limit,
                )
            reservation_id = f"res_{uuid.uuid4().hex}"
            self._reservations[reservation_id] = (budget_key, day, est)
            return reservation_id

    def settle(self, reservation_id: str, actual_tokens: int) -> int:
        """Release ``reservation_id`` and record ``max(0, actual_tokens)`` to daily usage.

        Idempotent: calling ``settle`` again for an already-settled or unknown reservation
        leaves usage unchanged and returns ``0``.
        """
        _require_non_blank(reservation_id, "reservation_id")
        actual = _require_int_not_bool(actual_tokens, "actual_tokens")
        applied = max(0, actual)

        with self._lock:
            entry = self._reservations.pop(reservation_id, None)
            if entry is None:
                return 0
            budget_key, day, _estimated = entry
            self._used[(budget_key, day)] = self._used.get((budget_key, day), 0) + applied
            return applied


def normalize_finish_reason(reason: str | None) -> str | None:
    """Normalize OpenAI, Anthropic, and gateway finish/stop reasons to canonical tokens."""
    if reason is None:
        return None
    cleaned = reason.strip().lower()
    if not cleaned:
        return None
    return _FINISH_REASON_ALIASES.get(cleaned, cleaned)


def is_truncated_reason(reason: str | None) -> bool:
    """Return True if a provider finish_reason / stop_reason indicates output truncation."""
    return normalize_finish_reason(reason) == "length"


def _try_decode_container(decoder: json.JSONDecoder, text: str) -> str | None:
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return None
    try:
        parsed = decoder.decode(stripped)
    except _NonFiniteJSONError as exc:
        raise LLMValidationError(str(exc), raw_text=text) from exc
    except RecursionError as exc:
        raise LLMValidationError(
            "JSON payload exceeds maximum nesting depth",
            raw_text=text,
        ) from exc
    except (json.JSONDecodeError, ValueError):
        return None
    if isinstance(parsed, (dict, list)):
        return stripped
    return None


def extract_json_payload(text: str) -> str:
    """Extract and validate a JSON object or array from raw, fenced, or prose-wrapped LLM text.

    Raises ``LLMValidationError`` if no valid RFC-8259 JSON object or array can be extracted.
    """
    if not text or not text.strip():
        raise LLMValidationError("LLM output was empty; expected JSON payload", raw_text=text)

    cleaned = text.lstrip("\ufeff").strip()
    decoder = json.JSONDecoder(parse_constant=_reject_non_finite_constant)

    # 1. Fast path: raw JSON object or array.
    direct = _try_decode_container(decoder, cleaned)
    if direct is not None:
        return direct

    # 2. Markdown code fences: prefer explicit ```json blocks before untagged ``` blocks.
    json_blocks: list[str] = []
    untagged_blocks: list[str] = []
    for match in _FENCED_BLOCK_RE.finditer(cleaned):
        lang = match.group(1).strip().lower()
        body = match.group(2)
        if lang == "json":
            json_blocks.append(body)
        elif lang == "":
            untagged_blocks.append(body)

    for block in (*json_blocks, *untagged_blocks):
        extracted = _try_decode_container(decoder, block)
        if extracted is not None:
            return extracted

    # 3. Prose-wrapped fallback: scan top-level JSON containers with string-aware raw_decode.
    last_close_brace = cleaned.rfind("}")
    last_close_bracket = cleaned.rfind("]")
    first_list_candidate: str | None = None

    idx = 0
    length = len(cleaned)
    attempts = 0
    while idx < length and attempts < _MAX_PROSE_SCAN_STARTS:
        next_obj = cleaned.find("{", idx) if idx <= last_close_brace else -1
        next_arr = cleaned.find("[", idx) if idx <= last_close_bracket else -1
        if next_obj == -1 and next_arr == -1:
            break
        if next_obj == -1:
            start = next_arr
        elif next_arr == -1:
            start = next_obj
        else:
            start = min(next_obj, next_arr)

        attempts += 1
        try:
            parsed, end_idx = decoder.raw_decode(cleaned, start)
        except _NonFiniteJSONError as exc:
            raise LLMValidationError(str(exc), raw_text=text) from exc
        except RecursionError as exc:
            raise LLMValidationError(
                "JSON payload exceeds maximum nesting depth",
                raw_text=text,
            ) from exc
        except json.JSONDecodeError as exc:
            # Advance past bytes already parsed inside an incomplete/malformed JSON structure
            # so nested sub-objects inside truncated JSON are never extracted as whole payloads.
            idx = max(start + 1, exc.pos)
            continue
        except ValueError:
            idx = start + 1
            continue

        if isinstance(parsed, dict):
            return cleaned[start:end_idx]
        if isinstance(parsed, list) and first_list_candidate is None:
            first_list_candidate = cleaned[start:end_idx]
        idx = end_idx

    if first_list_candidate is not None:
        return first_list_candidate

    raise LLMValidationError(
        "Could not extract a valid JSON object or array from LLM output",
        raw_text=text,
    )


def _utf8_byte_length(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value.encode("utf-8"))
    if isinstance(value, Mapping):
        return sum(_utf8_byte_length(k) + _utf8_byte_length(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return sum(_utf8_byte_length(item) for item in value)
    return len(str(value).encode("utf-8"))


def estimate_messages_tokens(messages: Sequence[Mapping[str, Any]]) -> int:
    """Conservatively estimate prompt tokens for chat messages without external tokenizer deps."""
    if not messages:
        return 0
    total = 2  # Assistant reply priming overhead.
    for msg in messages:
        byte_len = _utf8_byte_length(msg)
        total += 4 + (byte_len + 3) // 4
    return total


__all__ = [
    "CircuitBreaker",
    "TokenBudgetTracker",
    "estimate_messages_tokens",
    "extract_json_payload",
    "is_truncated_reason",
    "normalize_finish_reason",
]
