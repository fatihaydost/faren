"""Shared UTC datetime contract type and fixed-width SQLite UTC timestamp helpers."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from pydantic import AfterValidator

SQLITE_UTC_FORMAT: str = "%Y-%m-%dT%H:%M:%S.%fZ"


def validate_utc_datetime(value: datetime) -> datetime:
    """Reject naive datetimes and normalize timezone-aware datetimes to UTC."""
    if not isinstance(value, datetime):
        raise TypeError(f"Expected datetime, got {type(value).__name__}")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Datetime must be timezone-aware (naive datetimes are not allowed)")
    return value.astimezone(UTC)


UtcDatetime = Annotated[datetime, AfterValidator(validate_utc_datetime)]


def format_sqlite_utc(dt: datetime) -> str:
    """Format a timezone-aware datetime as canonical 27-char fixed-width UTC for SQLite TEXT."""
    utc_dt = validate_utc_datetime(dt)
    return (
        f"{utc_dt.year:04d}-{utc_dt.month:02d}-{utc_dt.day:02d}"
        f"T{utc_dt.hour:02d}:{utc_dt.minute:02d}:{utc_dt.second:02d}"
        f".{utc_dt.microsecond:06d}Z"
    )


def parse_sqlite_utc(value: str) -> datetime:
    """Parse a persisted UTC ISO-8601 timestamp string into a UTC-normalized datetime."""
    if not isinstance(value, str):
        raise TypeError(f"Expected str, got {type(value).__name__}")
    parsed = datetime.fromisoformat(value)
    return validate_utc_datetime(parsed)


__all__ = [
    "SQLITE_UTC_FORMAT",
    "UtcDatetime",
    "format_sqlite_utc",
    "parse_sqlite_utc",
    "validate_utc_datetime",
]
