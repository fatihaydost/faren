"""RFC 9110 Retry-After header parsing for LLMRouter rate-limit discipline (A3, R7e)."""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from faren.time import validate_utc_datetime

_DELTA_SECONDS_RE: re.Pattern[str] = re.compile(r"^(?:\d+(?:\.\d*)?|\.\d+)$")


def parse_retry_after(
    value: str | None,
    *,
    now_utc: datetime | None = None,
) -> float | None:
    """Parse an HTTP ``Retry-After`` header value into non-negative delay seconds.

    Supports non-negative delta-seconds (int/float) and RFC 9110 HTTP-date formats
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
    except (TypeError, ValueError, IndexError, OverflowError):
        return None

    if parsed_dt.tzinfo is None or parsed_dt.utcoffset() is None:
        # RFC 9110 §5.6.7: HTTP-date is always expressed in GMT/UTC (e.g. asctime() format).
        target_utc = parsed_dt.replace(tzinfo=UTC)
    else:
        target_utc = parsed_dt.astimezone(UTC)

    delta_s = (target_utc - reference_utc).total_seconds()
    if not math.isfinite(delta_s):
        return None
    return max(0.0, delta_s)


__all__ = ["parse_retry_after"]
