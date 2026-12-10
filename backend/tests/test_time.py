"""Tests for leaf faren.time (UtcDatetime, SQLite UTC helpers) and faren.ids."""

from __future__ import annotations

import ast
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

import faren.api.events_models as events_models_module
import faren.ids as ids_module
from faren.ids import (
    CROCKFORD_BASE32_ALPHABET,
    MAX_ULID_TIMESTAMP_MS,
    ULID_LENGTH,
    ULID_PATTERN,
    MonotonicULIDGenerator,
    is_valid_ulid,
    new_ulid,
)
from faren.time import (
    SQLITE_UTC_FORMAT,
    UtcDatetime,
    format_sqlite_utc,
    parse_sqlite_utc,
    validate_utc_datetime,
)


class _NullOffsetTZ(tzinfo):
    """Custom tzinfo returning None from utcoffset(), which Python treats as naive."""

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None


class _TimestampEnvelope(BaseModel):
    ts: UtcDatetime


def test_utc_datetime_rejects_naive_and_normalizes_offset() -> None:
    naive_dt = datetime(2026, 12, 9, 12, 0, 0)
    with pytest.raises(ValidationError):
        _TimestampEnvelope(ts=naive_dt)

    with pytest.raises(ValidationError):
        _TimestampEnvelope(ts=datetime(2026, 12, 9, 12, 0, 0, tzinfo=_NullOffsetTZ()))

    for naive_iso in ("2026-12-09T12:00:00", "2026-12-09T12:00:00.123456"):
        with pytest.raises(ValidationError):
            _TimestampEnvelope.model_validate({"ts": naive_iso})

    with pytest.raises(ValueError, match="timezone-aware"):
        validate_utc_datetime(naive_dt)

    plus_three = datetime(2026, 12, 9, 15, 30, 0, 500_000, tzinfo=timezone(timedelta(hours=3)))
    env_from_dt = _TimestampEnvelope(ts=plus_three)
    assert env_from_dt.ts == datetime(2026, 12, 9, 12, 30, 0, 500_000, tzinfo=UTC)
    assert env_from_dt.ts.tzinfo is UTC

    env_from_offset_str = _TimestampEnvelope.model_validate({"ts": "2026-12-09T15:30:00+03:00"})
    assert env_from_offset_str.ts == datetime(2026, 12, 9, 12, 30, 0, tzinfo=UTC)
    assert env_from_offset_str.ts.tzinfo is UTC

    env_from_z_str = _TimestampEnvelope.model_validate({"ts": "2026-12-09T12:30:00Z"})
    assert env_from_z_str.ts == datetime(2026, 12, 9, 12, 30, 0, tzinfo=UTC)
    assert env_from_z_str.ts.tzinfo is UTC

    restored = _TimestampEnvelope.model_validate_json(env_from_dt.model_dump_json())
    assert restored == env_from_dt
    assert restored.ts.tzinfo is UTC


def test_sqlite_utc_fixed_width_sorts_chronologically() -> None:
    assert SQLITE_UTC_FORMAT == "%Y-%m-%dT%H:%M:%S.%fZ"

    dt_zero_us = datetime(2026, 12, 9, 12, 0, 0, tzinfo=UTC)
    formatted_zero = format_sqlite_utc(dt_zero_us)
    assert formatted_zero == "2026-12-09T12:00:00.000000Z"
    assert formatted_zero.endswith(".000000Z")
    assert len(formatted_zero) == 27

    ordered_dts = [
        datetime(2025, 12, 31, 23, 59, 59, 999_999, tzinfo=UTC),
        datetime(2026, 1, 1, 0, 0, 0, 0, tzinfo=UTC),
        datetime(2026, 1, 1, 0, 0, 0, 1, tzinfo=UTC),
        datetime(2026, 12, 9, 15, 0, 0, 0, tzinfo=timezone(timedelta(hours=3))),
        datetime(2026, 12, 9, 12, 0, 0, 500_000, tzinfo=UTC),
        datetime(2026, 12, 9, 7, 0, 1, 0, tzinfo=timezone(timedelta(hours=-5))),
    ]
    formatted = [format_sqlite_utc(dt) for dt in ordered_dts]
    assert all(len(s) == 27 and s.endswith("Z") for s in formatted)

    for i in range(len(ordered_dts)):
        for j in range(len(ordered_dts)):
            assert (formatted[i] < formatted[j]) == (ordered_dts[i] < ordered_dts[j])

    for dt, text in zip(ordered_dts, formatted, strict=True):
        parsed = parse_sqlite_utc(text)
        assert parsed == dt.astimezone(UTC)
        assert parsed.tzinfo is UTC

    with pytest.raises(ValueError, match="timezone-aware"):
        format_sqlite_utc(datetime(2026, 12, 9, 12, 0, 0))

    for bad_text in ("", "2026-12-09T12:00:00", "2026-12-09T12:00:00.000000", "not-a-date"):
        with pytest.raises(ValueError):
            parse_sqlite_utc(bad_text)


def test_ids_leaf_module_and_api_reexports() -> None:
    assert CROCKFORD_BASE32_ALPHABET is events_models_module.CROCKFORD_BASE32_ALPHABET
    assert MAX_ULID_TIMESTAMP_MS is events_models_module.MAX_ULID_TIMESTAMP_MS
    assert ULID_LENGTH is events_models_module.ULID_LENGTH
    assert ULID_PATTERN is events_models_module.ULID_PATTERN
    assert MonotonicULIDGenerator is events_models_module.MonotonicULIDGenerator
    assert is_valid_ulid is events_models_module.is_valid_ulid
    assert new_ulid is events_models_module.new_ulid

    uid = new_ulid(1_469_918_176_385)
    assert len(uid) == ULID_LENGTH
    assert is_valid_ulid(uid)
    assert uid.startswith("01ARYZ6S41")

    # Leaf modules must never import from faren.api.
    for mod_path in (Path(ids_module.__file__ or ""), Path(format_sqlite_utc.__code__.co_filename)):
        tree = ast.parse(mod_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("faren.api")
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                assert not node.module.startswith("faren.api")
