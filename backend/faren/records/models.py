"""Core record schema, record, expectations, and R3/C1 batch validation contracts."""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Sequence
from datetime import date
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from faren.time import UtcDatetime

FieldType = Literal["str", "int", "float", "bool", "date", "url"]
DISALLOWED_KEY_FIELD_TYPES: frozenset[FieldType] = frozenset({"float", "bool"})
RecordStatus = Literal["active", "gone"]

KEY_SEPARATOR: str = "\x1f"
MAX_FIELD_LABEL_LENGTH: int = 40

_FIELD_NAME_RE: re.Pattern[str] = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ISO_DATE_RE: re.Pattern[str] = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_ALLOWED_URL_SCHEMES: frozenset[str] = frozenset({"http", "https"})


def is_valid_http_url(value: Any) -> bool:
    """Return True iff value is a strict absolute ``http://`` or ``https://`` URL (ADR-002 R3)."""
    if not isinstance(value, str) or not value:
        return False
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return False

    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return False

    if port is not None and port == 0:
        return False

    return parsed.scheme in _ALLOWED_URL_SCHEMES and bool(parsed.netloc) and bool(hostname)


class FieldDef(BaseModel):
    """Schema definition for a single typed record field."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    type: FieldType
    required: bool = True
    track_changes: bool = True
    label: str | None = None

    @field_validator("name")
    @classmethod
    def _validate_identifier_name(cls, value: str) -> str:
        if _FIELD_NAME_RE.fullmatch(value) is None:
            raise ValueError(
                f"Field name {value!r} must be a non-empty ASCII identifier "
                "([A-Za-z_][A-Za-z0-9_]*)"
            )
        return value

    @field_validator("label")
    @classmethod
    def _validate_optional_label(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if any(
            ch in ("\r", "\n")
            or ord(ch) < 0x20
            or ord(ch) == 0x7F
            or unicodedata.category(ch) in {"Cc", "Zl", "Zp"}
            for ch in value
        ):
            raise ValueError("Field label must be single-line and contain no control characters")
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Field label must not be empty or whitespace-only when provided")
        if len(trimmed) > MAX_FIELD_LABEL_LENGTH:
            raise ValueError(
                f"Field label must be at most {MAX_FIELD_LABEL_LENGTH} characters "
                f"(got {len(trimmed)})"
            )
        return trimmed


class RecordSchema(BaseModel):
    """Typed schema describing all fields emitted by a source extractor."""

    model_config = ConfigDict(extra="forbid")

    fields: list[FieldDef] = Field(..., min_length=1)

    @field_validator("fields")
    @classmethod
    def _validate_unique_field_names(cls, fields: list[FieldDef]) -> list[FieldDef]:
        seen: set[str] = set()
        duplicates: set[str] = set()
        for field in fields:
            if field.name in seen:
                duplicates.add(field.name)
            seen.add(field.name)
        if duplicates:
            dup_list = ", ".join(sorted(duplicates))
            raise ValueError(f"Duplicate field names in RecordSchema: {dup_list}")
        return fields

    def field_map(self) -> dict[str, FieldDef]:
        """Return a mapping of field name to its ``FieldDef``."""
        return {field.name: field for field in self.fields}


def schemas_match_for_lock(
    schema_a: RecordSchema,
    schema_b: RecordSchema,
    record_key_a: Sequence[str],
    record_key_b: Sequence[str],
) -> bool:
    """Return True iff two schemas and record_keys match for Schema Lock (C11: excludes label)."""
    if list(record_key_a) != list(record_key_b):
        return False
    sig_a = {
        (field.name, field.type, field.required, field.track_changes) for field in schema_a.fields
    }
    sig_b = {
        (field.name, field.type, field.required, field.track_changes) for field in schema_b.fields
    }
    return sig_a == sig_b


class Expectations(BaseModel):
    """Health and quality expectations for a source's extracted record batches (spec §3.1)."""

    model_config = ConfigDict(extra="forbid")

    min_records: int = Field(default=1, ge=0)
    can_be_empty: bool = False
    max_drop_ratio: float = Field(default=0.7, ge=0.0, le=1.0, allow_inf_nan=False)
    max_churn_ratio: float = Field(default=0.7, ge=0.0, le=1.0, allow_inf_nan=False)
    min_key_overlap: float = Field(default=0.6, ge=0.0, le=1.0, allow_inf_nan=False)
    min_fill_rate: float = Field(default=0.8, ge=0.0, le=1.0, allow_inf_nan=False)
    sample_records: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator(
        "min_records",
        "max_drop_ratio",
        "max_churn_ratio",
        "min_key_overlap",
        "min_fill_rate",
        mode="before",
    )
    @classmethod
    def _reject_bool_and_non_finite(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("Boolean value is not allowed for numeric field")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Numeric field must be finite")
        return value


class Record(BaseModel):
    """Persisted record snapshot tracked across source runs."""

    model_config = ConfigDict(extra="forbid")

    record_key: str = Field(..., min_length=1)
    data: dict[str, Any]
    status: RecordStatus = "active"
    first_seen: UtcDatetime
    last_seen: UtcDatetime

    @field_validator("record_key")
    @classmethod
    def _validate_non_blank_key(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("record_key must not be empty or whitespace-only")
        return value

    @model_validator(mode="after")
    def _validate_timestamps(self) -> Record:
        if self.last_seen < self.first_seen:
            raise ValueError("last_seen must be greater than or equal to first_seen")
        return self


def normalize_key_value(value: Any) -> str:
    """Normalize a record key component with NFC + trim + whitespace collapse only (C1).

    Strictly case-preserving (never calls ``.lower()``) so case-sensitive IDs and URL slugs
    do not collide. Rejects ``float`` and ``bool`` values per spec §3.1.
    """
    if value is None:
        raise ValueError("Key value must not be None")
    if isinstance(value, bool):
        raise ValueError("Key value must not be bool")
    if isinstance(value, float):
        raise ValueError("Key value must not be float")
    if isinstance(value, (dict, list, set, tuple)):
        raise ValueError(f"Key value must be a scalar, got {type(value).__name__}")
    return " ".join(unicodedata.normalize("NFC", str(value)).strip().split())


def build_canonical_record_key(data: dict[str, Any], key_fields: list[str]) -> str:
    """Build a canonical record key from ordered ``key_fields`` using ``\\x1f`` separator."""
    if not key_fields:
        raise ValueError("key_fields must not be empty")

    parts: list[str] = []
    for field_name in key_fields:
        if field_name not in data:
            raise ValueError(f"Missing key field {field_name!r}")
        normalized = normalize_key_value(data[field_name])
        if not normalized:
            raise ValueError(f"Key field {field_name!r} normalized to an empty string")
        parts.append(normalized)

    return KEY_SEPARATOR.join(parts)


def _is_filled(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def _validate_field_value(field: FieldDef, value: Any) -> str | None:
    """Validate a single non-None value against ``field.type``; return error text or None."""
    field_type = field.type

    if field_type == "str":
        if not isinstance(value, str):
            return f"expected str, got {type(value).__name__}"
        if field.required and not value.strip():
            return "required string field must not be empty or whitespace-only"
        return None

    if field_type == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            return f"expected int (not bool), got {type(value).__name__}"
        return None

    if field_type == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return f"expected finite float (not bool), got {type(value).__name__}"
        if not math.isfinite(value):
            return "float value must be finite (NaN/Inf rejected)"
        return None

    if field_type == "bool":
        if not isinstance(value, bool):
            return f"expected bool, got {type(value).__name__}"
        return None

    if field_type == "date":
        if not isinstance(value, str):
            return f"expected YYYY-MM-DD date string, got {type(value).__name__}"
        if _ISO_DATE_RE.fullmatch(value) is None:
            return f"date value {value!r} must match exact YYYY-MM-DD format"
        try:
            date.fromisoformat(value)
        except ValueError:
            return f"date value {value!r} is not a valid calendar date"
        return None

    if field_type == "url":
        if not is_valid_http_url(value):
            return f"url value {value!r} must be an absolute http:// or https:// URL"
        return None

    return f"unsupported field type {field_type!r}"  # pragma: no cover


def _validate_key_definition(
    fields_by_name: dict[str, FieldDef],
    record_key: list[str],
) -> list[str]:
    """Validate that ``record_key`` is a non-empty list of unique required schema fields."""
    errors: list[str] = []
    if not record_key:
        return ["record_key must not be empty"]

    seen_key_fields: set[str] = set()
    for key_field in record_key:
        if key_field in seen_key_fields:
            errors.append(f"record_key contains duplicate field {key_field!r}")
            continue
        seen_key_fields.add(key_field)

        field_def = fields_by_name.get(key_field)
        if field_def is None:
            errors.append(f"record_key field {key_field!r} is not defined in RecordSchema")
            continue
        if not field_def.required:
            errors.append(f"record_key field {key_field!r} must be a required field")
        if field_def.type in DISALLOWED_KEY_FIELD_TYPES:
            errors.append(
                f"record_key field {key_field!r} has disallowed type {field_def.type!r} "
                "(float and bool fields are forbidden in record_key)"
            )

    return errors


def validate_record_batch(
    raw_records: list[dict[str, Any]],
    schema: RecordSchema,
    record_key: list[str],
) -> tuple[list[tuple[str, dict[str, Any]]], float, list[str]]:
    """Validate raw extractor records against ``schema`` and ``record_key`` (ADR-002 R3 & C1).

    Returns ``(validated_records, fill_rate, errors)`` where:
    - ``validated_records`` is a list of ``(canonical_key, record_data)`` tuples for valid records
      with unique normalized keys.
    - ``fill_rate`` is the fraction of declared schema cells across ``raw_records`` holding valid,
      non-null, non-blank values (``0.0`` when ``raw_records`` is empty).
    - ``errors`` collects all schema, type, R3 URL, undeclared-field, and duplicate-key violations.
    """
    fields_by_name = schema.field_map()
    key_errors = _validate_key_definition(fields_by_name, record_key)
    if key_errors:
        return [], 0.0, key_errors

    if not raw_records:
        return [], 0.0, []

    key_field_set = set(record_key)
    validated: list[tuple[str, dict[str, Any]]] = []
    errors: list[str] = []
    seen_keys: dict[str, int] = {}
    filled_cells = 0
    total_cells = len(raw_records) * len(schema.fields)

    for idx, raw_record in enumerate(raw_records):
        if not isinstance(raw_record, dict):
            errors.append(f"Record[{idx}]: expected dict, got {type(raw_record).__name__}")
            continue

        record_errors: list[str] = []
        key_field_failed = False

        undeclared = sorted(str(name) for name in raw_record if name not in fields_by_name)
        if undeclared:
            record_errors.append(f"Record[{idx}]: undeclared field(s): {', '.join(undeclared)}")

        for field_def in schema.fields:
            if field_def.name not in raw_record or raw_record[field_def.name] is None:
                if field_def.required:
                    record_errors.append(
                        f"Record[{idx}].{field_def.name}: required field is missing or null"
                    )
                    if field_def.name in key_field_set:
                        key_field_failed = True
                continue

            value = raw_record[field_def.name]
            field_error = _validate_field_value(field_def, value)
            if field_error is not None:
                record_errors.append(f"Record[{idx}].{field_def.name}: {field_error}")
                if field_def.name in key_field_set:
                    key_field_failed = True
                continue

            if _is_filled(value):
                filled_cells += 1

        canonical_key: str | None = None
        if not key_field_failed:
            try:
                canonical_key = build_canonical_record_key(raw_record, record_key)
            except ValueError as exc:
                record_errors.append(f"Record[{idx}]: {exc}")
            else:
                if canonical_key in seen_keys:
                    first_idx = seen_keys[canonical_key]
                    record_errors.append(
                        f"Record[{idx}]: duplicate normalized record_key {canonical_key!r} "
                        f"(first seen at Record[{first_idx}])"
                    )
                else:
                    seen_keys[canonical_key] = idx

        if record_errors:
            errors.extend(record_errors)
        elif canonical_key is not None:
            validated.append((canonical_key, dict(raw_record)))

    fill_rate = filled_cells / total_cells if total_cells > 0 else 0.0
    return validated, fill_rate, errors


__all__ = [
    "DISALLOWED_KEY_FIELD_TYPES",
    "KEY_SEPARATOR",
    "MAX_FIELD_LABEL_LENGTH",
    "Expectations",
    "FieldDef",
    "FieldType",
    "Record",
    "RecordSchema",
    "RecordStatus",
    "build_canonical_record_key",
    "is_valid_http_url",
    "normalize_key_value",
    "schemas_match_for_lock",
    "validate_record_batch",
]
