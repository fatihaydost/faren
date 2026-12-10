"""Tests for Core Contracts Group 1: RecordSchema, Record, Expectations, and R3/C1 validation."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import ValidationError

from faren.records import (
    Expectations,
    FieldDef,
    Record,
    RecordSchema,
    build_canonical_record_key,
    normalize_key_value,
    validate_record_batch,
)
from faren.records.models import DISALLOWED_KEY_FIELD_TYPES


def test_record_schema_rejects_duplicate_field_names_and_extra_fields() -> None:
    schema = RecordSchema(
        fields=[
            FieldDef(name="id", type="str"),
            FieldDef(name="title", type="str", required=True, track_changes=True),
            FieldDef(name="views", type="int", required=False, track_changes=False),
        ]
    )

    fmap = schema.field_map()
    assert list(fmap.keys()) == ["id", "title", "views"]
    assert fmap["id"].required is True
    assert fmap["id"].track_changes is True
    assert fmap["views"].required is False
    assert fmap["views"].track_changes is False

    # JSON round-trip preserves schema cleanly.
    reloaded = RecordSchema.model_validate_json(schema.model_dump_json())
    assert reloaded == schema

    # Duplicate field names are rejected.
    with pytest.raises(ValidationError, match="Duplicate field names"):
        RecordSchema(
            fields=[
                FieldDef(name="id", type="str"),
                FieldDef(name="id", type="int"),
            ]
        )

    # Empty fields list is rejected.
    with pytest.raises(ValidationError):
        RecordSchema(fields=[])

    # Extra fields are forbidden on both RecordSchema and FieldDef.
    with pytest.raises(ValidationError):
        RecordSchema.model_validate(
            {
                "fields": [{"name": "id", "type": "str"}],
                "unexpected": True,
            }
        )

    with pytest.raises(ValidationError):
        FieldDef.model_validate(
            {
                "name": "id",
                "type": "str",
                "extra_flag": 1,
            }
        )

    # Invalid identifier-like names and unknown field types are rejected.
    for bad_name in ("", "   ", " id", "id ", "1bad", "bad-name", "bad name", "a.b", "id\n"):
        with pytest.raises(ValidationError):
            FieldDef(name=bad_name, type="str")

    with pytest.raises(ValidationError):
        FieldDef.model_validate({"name": "payload", "type": "json"})


def test_expectations_rejects_out_of_range_ratios() -> None:
    # Defaults must match architecture spec §3.1 verbatim.
    defaults = Expectations()
    assert defaults.min_records == 1
    assert defaults.can_be_empty is False
    assert defaults.max_drop_ratio == 0.7
    assert defaults.max_churn_ratio == 0.7
    assert defaults.min_key_overlap == 0.6
    assert defaults.min_fill_rate == 0.8
    assert defaults.sample_records == []

    # Boundary values 0.0 / 1.0 and min_records=0 are accepted.
    boundary = Expectations(
        min_records=0,
        can_be_empty=True,
        max_drop_ratio=0.0,
        max_churn_ratio=1.0,
        min_key_overlap=0.0,
        min_fill_rate=1.0,
        sample_records=[{"id": "B-1"}],
    )
    assert Expectations.model_validate_json(boundary.model_dump_json()) == boundary

    # Out-of-range ratios and negative min_records are rejected.
    with pytest.raises(ValidationError):
        Expectations(max_churn_ratio=1.5)
    with pytest.raises(ValidationError):
        Expectations(min_records=-1)
    with pytest.raises(ValidationError):
        Expectations(max_drop_ratio=-0.01)
    with pytest.raises(ValidationError):
        Expectations(min_key_overlap=1.01)
    with pytest.raises(ValidationError):
        Expectations(min_fill_rate=-0.1)

    # Non-finite floats (NaN / Inf) and booleans for numeric fields are rejected.
    with pytest.raises(ValidationError):
        Expectations(max_churn_ratio=math.nan)
    with pytest.raises(ValidationError):
        Expectations(max_drop_ratio=math.inf)
    with pytest.raises(ValidationError):
        Expectations(min_fill_rate=-math.inf)
    with pytest.raises(ValidationError):
        Expectations.model_validate({"min_records": True})
    with pytest.raises(ValidationError):
        Expectations.model_validate({"max_churn_ratio": False})

    # Extra fields are forbidden.
    with pytest.raises(ValidationError):
        Expectations.model_validate({"unknown_threshold": 0.5})


def test_record_round_trip_json() -> None:
    t0 = datetime(2026, 12, 9, 12, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=2)

    record = Record(
        record_key="KBU\x1fburs-2026",
        data={
            "org": "KBU",
            "slug": "burs-2026",
            "title": "Merit Scholarship",
            "url": "https://example.org/burs/2026",
        },
        status="active",
        first_seen=t0,
        last_seen=t1,
    )

    payload = record.model_dump_json()
    restored = Record.model_validate_json(payload)
    assert restored == record

    # Baseline record where last_seen == first_seen and status == "gone" are valid.
    baseline_gone = Record(
        record_key="B-1",
        data={"id": "B-1"},
        status="gone",
        first_seen=t0,
        last_seen=t0,
    )
    assert Record.model_validate_json(baseline_gone.model_dump_json()) == baseline_gone

    # Offset-aware timestamps normalize to UTC.
    plus_three_t0 = datetime(2026, 12, 9, 15, 0, 0, tzinfo=timezone(timedelta(hours=3)))
    plus_three_t1 = datetime(2026, 12, 9, 16, 0, 0, tzinfo=timezone(timedelta(hours=3)))
    offset_record = Record(
        record_key="B-2",
        data={"id": "B-2"},
        status="active",
        first_seen=plus_three_t0,
        last_seen=plus_three_t1,
    )
    assert offset_record.first_seen == t0
    assert offset_record.first_seen.tzinfo is UTC
    assert offset_record.last_seen == t0 + timedelta(hours=1)
    assert offset_record.last_seen.tzinfo is UTC

    # last_seen < first_seen is rejected.
    with pytest.raises(ValidationError, match="last_seen"):
        Record(
            record_key="B-3",
            data={"id": "B-3"},
            status="active",
            first_seen=t1,
            last_seen=t0,
        )

    # Naive timestamps are rejected on first_seen and last_seen (both datetime and ISO string).
    naive_t0 = datetime(2026, 12, 9, 12, 0, 0)
    naive_t1 = datetime(2026, 12, 9, 13, 0, 0)
    with pytest.raises(ValidationError, match="timezone-aware"):
        Record(
            record_key="B-4",
            data={"id": "B-4"},
            status="active",
            first_seen=naive_t0,
            last_seen=naive_t1,
        )
    with pytest.raises(ValidationError, match="timezone-aware"):
        Record(
            record_key="B-5",
            data={"id": "B-5"},
            status="active",
            first_seen=t0,
            last_seen=naive_t1,
        )
    with pytest.raises(ValidationError, match="timezone-aware"):
        Record.model_validate(
            {
                "record_key": "B-5b",
                "data": {"id": "B-5b"},
                "status": "active",
                "first_seen": "2026-12-09T12:00:00",
                "last_seen": "2026-12-09T13:00:00Z",
            }
        )

    # Invalid status, empty/whitespace record_key, and extra fields are rejected.
    with pytest.raises(ValidationError):
        Record.model_validate(
            {
                "record_key": "B-6",
                "data": {},
                "status": "deleted",
                "first_seen": t0,
                "last_seen": t0,
            }
        )
    for bad_key in ("", "   ", "\t\n"):
        with pytest.raises(ValidationError):
            Record(
                record_key=bad_key,
                data={},
                status="active",
                first_seen=t0,
                last_seen=t0,
            )
    with pytest.raises(ValidationError):
        Record.model_validate(
            {
                "record_key": "B-7",
                "data": {},
                "status": "active",
                "first_seen": t0,
                "last_seen": t0,
                "extra": "nope",
            }
        )


def test_validate_record_batch_rejects_relative_and_javascript_urls() -> None:
    schema = RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True),
            FieldDef(name="url", type="url", required=True),
        ]
    )

    bad_urls = [
        "/burs/1",
        "//example.org/burs/1",
        "javascript:alert(1)",
        "JAVASCRIPT:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "ftp://example.com/file.pdf",
        "file:///etc/passwd",
        "",
        "   ",
        "https://",
        "https:///missing-host",
        "https://:8080/no-host",
        "https://example.org:0/zero-port",
        "https://example.org:99999/bad-port",
        " https://example.org/leading-space",
        "https://example.org/a\n",
    ]
    raw_records = [{"id": f"bad-{idx}", "url": bad_url} for idx, bad_url in enumerate(bad_urls)]
    raw_records.extend(
        [
            {"id": "ok-https", "url": "https://example.org/a"},
            {"id": "ok-http", "url": "http://example.org:8080/burs/1?lang=tr#detail"},
        ]
    )

    valid, fill_rate, errors = validate_record_batch(raw_records, schema, ["id"])

    assert [key for key, _ in valid] == ["ok-https", "ok-http"]
    assert valid[0][1]["url"] == "https://example.org/a"
    assert valid[1][1]["url"] == "http://example.org:8080/burs/1?lang=tr#detail"
    assert len(errors) == len(bad_urls)
    assert all("url" in err for err in errors)
    # 18 records x 2 fields = 36 cells; all 18 ids valid + 2 valid urls = 20 filled.
    assert fill_rate == pytest.approx(20 / 36)


def test_validate_record_batch_rejects_duplicate_normalized_keys_and_preserves_case() -> None:
    schema = RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True),
            FieldDef(name="title", type="str", required=True),
        ]
    )

    # Whitespace trim + internal collapse collides as duplicate key.
    ws_records = [
        {"id": " B-1 ", "title": "First"},
        {"id": "B-1", "title": "Second"},
        {"id": "B  \t 2", "title": "Third"},
        {"id": "B 2", "title": "Fourth"},
    ]
    ws_valid, _, ws_errors = validate_record_batch(ws_records, schema, ["id"])
    assert [key for key, _ in ws_valid] == ["B-1", "B 2"]
    assert len(ws_errors) == 2
    assert all("duplicate" in err.lower() for err in ws_errors)

    # Unicode NFC vs NFD equivalents collide as duplicate key.
    nfc_id = "caf\u00e9"
    nfd_id = "cafe\u0301"
    assert nfc_id != nfd_id
    assert normalize_key_value(nfc_id) == normalize_key_value(nfd_id) == nfc_id

    unicode_records = [
        {"id": nfc_id, "title": "Composed"},
        {"id": nfd_id, "title": "Decomposed"},
    ]
    uni_valid, _, uni_errors = validate_record_batch(unicode_records, schema, ["id"])
    assert [key for key, _ in uni_valid] == [nfc_id]
    assert len(uni_errors) == 1
    assert "duplicate" in uni_errors[0].lower()

    # Case differences MUST remain distinct (C1 — strictly case-preserving, NO .lower()).
    case_records = [
        {"id": "AbC", "title": "Mixed Case"},
        {"id": "abc", "title": "Lower Case"},
        {"id": "ABC", "title": "Upper Case"},
    ]
    case_valid, case_fill_rate, case_errors = validate_record_batch(case_records, schema, ["id"])
    assert case_errors == []
    assert case_fill_rate == 1.0
    assert [key for key, _ in case_valid] == ["AbC", "abc", "ABC"]


def test_validate_record_batch_supports_composite_record_key_and_computes_fill_rate() -> None:
    schema = RecordSchema(
        fields=[
            FieldDef(name="org", type="str", required=True),
            FieldDef(name="slug", type="str", required=True),
            FieldDef(name="title", type="str", required=True),
            FieldDef(name="amount", type="int", required=False),
            FieldDef(name="featured", type="bool", required=False),
        ]
    )

    # Single-field vs composite key builder behavior.
    assert build_canonical_record_key({"org": "  KBU  "}, ["org"]) == "KBU"
    assert (
        build_canonical_record_key({"org": "  KBU  ", "slug": "burs\t2026"}, ["org", "slug"])
        == "KBU\x1fburs 2026"
    )
    # Delimiter character (\x1f) inside values is collapsed as whitespace, preventing collision.
    assert build_canonical_record_key({"org": "a\x1fb", "slug": "c"}, ["org", "slug"]) != (
        build_canonical_record_key({"org": "a", "slug": "b\x1fc"}, ["org", "slug"])
    )

    # Zero / False optional values count as filled; None / omitted / blank optional str do not.
    raw_records: list[dict[str, Any]] = [
        {"org": " KBU ", "slug": "burs-1", "title": "Burs 1", "amount": 0, "featured": False},
        {"org": "KBU", "slug": "burs-2", "title": "Burs 2", "amount": None},
    ]
    valid, fill_rate, errors = validate_record_batch(raw_records, schema, ["org", "slug"])

    assert errors == []
    assert [key for key, _ in valid] == ["KBU\x1fburs-1", "KBU\x1fburs-2"]
    # Record 0: 5/5 filled (including 0 and False); Record 1: 3/5 filled -> 8/10 = 0.8.
    assert fill_rate == pytest.approx(0.8)

    # Mutating original input dict does not mutate returned validated copy.
    raw_records[0]["title"] = "Mutated"
    assert valid[0][1]["title"] == "Burs 1"

    # Composite duplicate detection across normalized fields.
    dup_records = [
        {"org": "KBU", "slug": "burs-1", "title": "One"},
        {"org": " KBU ", "slug": "burs-1 ", "title": "Two"},
    ]
    dup_valid, _, dup_errors = validate_record_batch(dup_records, schema, ["org", "slug"])
    assert len(dup_valid) == 1
    assert len(dup_errors) == 1
    assert "duplicate" in dup_errors[0].lower()

    # Empty batch returns empty validated list, 0.0 fill_rate, and zero errors.
    empty_valid, empty_fill, empty_errors = validate_record_batch([], schema, ["org", "slug"])
    assert empty_valid == []
    assert empty_fill == 0.0
    assert empty_errors == []


def test_validate_record_batch_enforces_strict_field_types_and_key_rules() -> None:
    schema = RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True),
            FieldDef(name="count", type="int", required=True),
            FieldDef(name="score", type="float", required=True),
            FieldDef(name="active", type="bool", required=True),
            FieldDef(name="deadline", type="date", required=True),
            FieldDef(name="url", type="url", required=True),
            FieldDef(name="note", type="str", required=False),
        ]
    )

    good_record: dict[str, Any] = {
        "id": "R-1",
        "count": 5,
        "score": 10,  # int is accepted for float JSON numbers
        "active": True,
        "deadline": "2024-02-29",  # valid leap-day YYYY-MM-DD
        "url": "https://example.org/r/1",
        "note": "",  # blank optional str is valid (contributes 0 to fill_rate)
    }
    valid, fill_rate, errors = validate_record_batch([good_record], schema, ["id"])
    assert errors == []
    assert len(valid) == 1
    assert fill_rate == pytest.approx(6 / 7)

    # Reject bool for int/float, float for int, non-finite float, int/str for bool,
    # non-YYYY-MM-DD or invalid calendar dates, non-ASCII digits, blank required str,
    # undeclared fields, and missing required fields.
    bad_cases: list[tuple[dict[str, Any], str]] = [
        ({**good_record, "count": True}, "count"),
        ({**good_record, "count": 5.0}, "count"),
        ({**good_record, "score": False}, "score"),
        ({**good_record, "score": math.nan}, "score"),
        ({**good_record, "score": math.inf}, "score"),
        ({**good_record, "score": -math.inf}, "score"),
        ({**good_record, "active": 1}, "active"),
        ({**good_record, "active": "true"}, "active"),
        ({**good_record, "deadline": "20261209"}, "deadline"),
        ({**good_record, "deadline": "2026-W50-3"}, "deadline"),
        ({**good_record, "deadline": "2026-02-30"}, "deadline"),
        ({**good_record, "deadline": "2025-02-29"}, "deadline"),
        ({**good_record, "deadline": "2026-12-09\n"}, "deadline"),
        (
            {**good_record, "deadline": "\u0662\u0660\u0662\u0666-\u0661\u0662-\u0660\u0669"},
            "deadline",
        ),
        ({**good_record, "id": "   "}, "id"),
        ({**good_record, "extra_col": "boom"}, "undeclared"),
        ({k: v for k, v in good_record.items() if k != "url"}, "url"),
    ]
    for bad_record, expected_substr in bad_cases:
        res_valid, _, res_errors = validate_record_batch([bad_record], schema, ["id"])
        assert res_valid == [], f"Expected rejection for {expected_substr}: {bad_record}"
        assert res_errors, f"Expected error for {expected_substr}"
        assert any(expected_substr in err.lower() for err in res_errors), res_errors

    # Invalid record_key definitions are rejected cleanly.
    for bad_key_fields in ([], ["id", "id"], ["missing"], ["note"]):
        res_valid, res_fill, res_errors = validate_record_batch(
            [good_record], schema, bad_key_fields
        )
        assert res_valid == []
        assert res_fill == 0.0
        assert res_errors

    # Direct normalize_key_value / build_canonical_record_key negative cases.
    with pytest.raises(ValueError, match="None"):
        normalize_key_value(None)
    with pytest.raises(ValueError, match="float"):
        normalize_key_value(math.nan)
    with pytest.raises(ValueError, match="empty"):
        build_canonical_record_key({"id": "1"}, [])
    with pytest.raises(ValueError, match="Missing"):
        build_canonical_record_key({}, ["id"])
    with pytest.raises(ValueError, match="empty"):
        build_canonical_record_key({"id": "   "}, ["id"])


def test_validate_record_batch_rejects_float_and_bool_key_fields() -> None:
    assert DISALLOWED_KEY_FIELD_TYPES == frozenset({"float", "bool"})

    schema = RecordSchema(
        fields=[
            FieldDef(name="id", type="str", required=True),
            FieldDef(name="rank", type="int", required=True),
            FieldDef(name="published", type="date", required=True),
            FieldDef(name="link", type="url", required=True),
            FieldDef(name="price", type="float", required=True),
            FieldDef(name="flag", type="bool", required=True),
        ]
    )
    sample_row: dict[str, Any] = {
        "id": "A-1",
        "rank": 7,
        "published": "2026-12-09",
        "link": "https://example.org/item/1",
        "price": 19.95,
        "flag": True,
    }

    # float and bool fields are rejected in single and composite record_key definitions.
    for bad_key_fields, expected_type in (
        (["price"], "float"),
        (["flag"], "bool"),
        (["id", "price"], "float"),
        (["id", "flag"], "bool"),
    ):
        valid, fill_rate, errors = validate_record_batch([sample_row], schema, bad_key_fields)
        assert valid == []
        assert fill_rate == 0.0
        assert errors
        assert any(expected_type in err for err in errors)

        # Also rejected on empty batch.
        empty_valid, empty_fill, empty_errors = validate_record_batch([], schema, bad_key_fields)
        assert empty_valid == []
        assert empty_fill == 0.0
        assert empty_errors

    # Allowed scalar key types (str, int, date, url) continue to work.
    valid_ok, fill_ok, errors_ok = validate_record_batch(
        [sample_row], schema, ["id", "rank", "published", "link"]
    )
    assert errors_ok == []
    assert fill_ok == 1.0
    assert valid_ok[0][0] == "A-1\x1f7\x1f2026-12-09\x1fhttps://example.org/item/1"

    # Direct normalize_key_value / build_canonical_record_key reject float and bool.
    for bad_float in (1.5, 0.0, math.nan, math.inf):
        with pytest.raises(ValueError, match="float"):
            normalize_key_value(bad_float)
    for bad_bool in (True, False):
        with pytest.raises(ValueError, match="bool"):
            normalize_key_value(bad_bool)
    assert normalize_key_value(42) == "42"

    with pytest.raises(ValueError, match="float"):
        build_canonical_record_key({"price": 1.5}, ["price"])
    with pytest.raises(ValueError, match="bool"):
        build_canonical_record_key({"flag": True}, ["flag"])
