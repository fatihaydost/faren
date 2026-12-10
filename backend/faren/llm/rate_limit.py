"""RFC 9110 Retry-After parsing and in-memory per-API-key RPM limiter (A3, R7e, b2)."""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
import threading
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

from faren.llm.models import LLMRouterError
from faren.time import validate_utc_datetime

_DELTA_SECONDS_RE: re.Pattern[str] = re.compile(r"^(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)$", re.ASCII)
_KEY_FINGERPRINT_HEX_LEN: int = 12


def _require_non_blank(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    return value


def _require_positive_finite(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric <= 0.0:
        raise ValueError(f"{field_name} must be finite and > 0")
    return numeric


def _require_non_negative_finite(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0.0:
        raise ValueError(f"{field_name} must be finite and >= 0")
    return numeric


def _require_finite(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"{field_name} must be finite")
    return numeric


def _require_int_at_least(value: Any, minimum: int, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer")
    if value < minimum:
        raise ValueError(f"{field_name} must be >= {minimum}")
    return value


def api_key_fingerprint(api_key: str) -> str:
    """Return a deterministic non-reversible ``'key:<12-hex>'`` SHA-256 prefix for ``api_key``."""
    if not isinstance(api_key, str):
        raise TypeError("api_key must be a str")
    digest = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:_KEY_FINGERPRINT_HEX_LEN]
    return f"key:{digest}"


class LocalRpmLimitError(LLMRouterError):
    """Raised when local per-API-key RPM token wait would exceed the call deadline (b2)."""

    def __init__(
        self,
        wait_s: float,
        *,
        key_fingerprint: str | None = None,
        remaining_s: float | None = None,
        message: str | None = None,
    ) -> None:
        validated_wait = _require_non_negative_finite(wait_s, "wait_s")
        validated_remaining = (
            max(0.0, _require_finite(remaining_s, "remaining_s"))
            if remaining_s is not None
            else None
        )
        self.wait_s: float = validated_wait
        self.key_fingerprint: str | None = key_fingerprint
        self.remaining_s: float | None = validated_remaining
        if message is not None:
            detail = message
        else:
            parts = [f"Local RPM limit wait ({validated_wait:.3f}s)"]
            if validated_remaining is not None:
                parts.append(f"exceeds remaining call deadline ({validated_remaining:.3f}s)")
            else:
                parts.append("exceeds call deadline")
            if key_fingerprint is not None:
                parts.append(f"for {key_fingerprint}")
            detail = " ".join(parts)
        super().__init__(detail)


class KeyedRpmLimiter:
    """In-memory per-API-key-fingerprint token-bucket RPM limiter with injectable clock (A3).

    Uses GCRA (Generic Cell Rate Algorithm) virtual-schedule reservation under a short
    non-blocking lock so concurrent coroutines sharing a key never double-spend burst
    tokens and deadline-rejected callers abort immediately without head-of-line blocking.
    """

    def __init__(
        self,
        requests_per_minute: float,
        *,
        burst: int | None = None,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        rpm = _require_positive_finite(requests_per_minute, "requests_per_minute")
        resolved_burst = 1 if burst is None else _require_int_at_least(burst, 1, "burst")

        self._requests_per_minute: float = rpm
        self._burst: int = resolved_burst
        self._interval_s: float = 60.0 / rpm
        self._clock: Callable[[], float] = clock or time.monotonic
        self._sleep: Callable[[float], Awaitable[None]] = sleep_fn or asyncio.sleep
        self._lock = threading.Lock()
        # Maps key_fingerprint -> Theoretical Arrival Time (when bucket refills to full burst).
        self._buckets: dict[str, float] = {}

    @property
    def requests_per_minute(self) -> float:
        """Return configured sustained requests-per-minute ceiling."""
        return self._requests_per_minute

    @property
    def burst(self) -> int:
        """Return configured burst capacity in requests."""
        return self._burst

    @property
    def interval_s(self) -> float:
        """Return emission interval between sustained requests in seconds."""
        return self._interval_s

    @property
    def tracked_keys(self) -> frozenset[str]:
        """Return a snapshot of key fingerprints currently tracked by the limiter."""
        with self._lock:
            return frozenset(self._buckets.keys())

    async def acquire(
        self,
        key_fingerprint: str,
        *,
        deadline: float | None = None,
    ) -> float:
        """Acquire one request token for ``key_fingerprint``, waiting if permitted by ``deadline``.

        Returns seconds waited (``0.0`` when satisfied immediately from burst capacity).
        If the required wait would reach or exceed ``deadline - clock()`` (or the deadline has
        already passed), raises ``LocalRpmLimitError(wait_s)`` immediately without sleeping or
        mutating the bucket.
        """
        key = _require_non_blank(key_fingerprint, "key_fingerprint")
        validated_deadline = _require_finite(deadline, "deadline") if deadline is not None else None

        with self._lock:
            now = self._clock()
            prev_tat = self._buckets.get(key)
            base = now if prev_tat is None or prev_tat < now else prev_tat
            allow_at = base - (self._burst - 1) * self._interval_s
            raw_wait = allow_at - now
            if raw_wait <= 0.0 or math.isclose(allow_at, now, rel_tol=1e-12, abs_tol=1e-12):
                wait_s = 0.0
            else:
                wait_s = raw_wait

            if validated_deadline is not None:
                remaining = validated_deadline - now
                if remaining <= 0.0 or wait_s >= remaining:
                    raise LocalRpmLimitError(
                        wait_s,
                        key_fingerprint=key,
                        remaining_s=max(0.0, remaining),
                    )

            new_tat = base + self._interval_s
            self._buckets[key] = new_tat

        if wait_s > 0.0:
            try:
                await self._sleep(wait_s)
            except BaseException:
                # Roll back only if no subsequent coroutine reserved a slot behind us.
                with self._lock:
                    if self._buckets.get(key) == new_tat:
                        if prev_tat is None:
                            self._buckets.pop(key, None)
                        else:
                            self._buckets[key] = prev_tat
                raise

        return wait_s


def parse_retry_after(
    value: str | None,
    *,
    now_utc: datetime | None = None,
) -> float | None:
    """Parse an HTTP ``Retry-After`` header value into non-negative delay seconds.

    Supports non-negative ASCII delta-seconds (int/float) and RFC 9110 HTTP-date formats
    via ``email.utils.parsedate_to_datetime``. Past HTTP-dates are clamped to ``0.0``.
    Malformed, blank, negative, or non-finite values return ``None``.
    """
    reference_utc = validate_utc_datetime(now_utc) if now_utc is not None else datetime.now(UTC)

    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None

    if _DELTA_SECONDS_RE.fullmatch(raw) is not None:
        try:
            seconds = float(raw)
        except ValueError:
            return None
        if not math.isfinite(seconds) or seconds < 0.0:
            return None
        return 0.0 if seconds == 0.0 else seconds

    try:
        parsed_dt = parsedate_to_datetime(raw)
        if parsed_dt.tzinfo is None or parsed_dt.utcoffset() is None:
            # RFC 9110 §5.6.7: HTTP-date is always expressed in GMT/UTC (e.g. asctime() format).
            target_utc = parsed_dt.replace(tzinfo=UTC)
        else:
            target_utc = parsed_dt.astimezone(UTC)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None

    delta_s = (target_utc - reference_utc).total_seconds()
    if not math.isfinite(delta_s):
        return None
    return max(0.0, delta_s)


__all__ = [
    "KeyedRpmLimiter",
    "LocalRpmLimitError",
    "api_key_fingerprint",
    "parse_retry_after",
]
