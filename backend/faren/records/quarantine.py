"""Pure deterministic low/zero-record anomaly guard and mass-churn quarantine evaluator."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from faren.ids import new_ulid
from faren.radar.models import ChangeEvent
from faren.records.diff import DiffOutcome
from faren.records.models import Expectations, Record, RecordSchema, normalize_key_value
from faren.time import validate_utc_datetime

AnomalyKind = Literal["clean", "low_record_suspect", "key_drift", "bulk_rotation"]

KEY_DRIFT_MATCH_THRESHOLD: float = 0.5
MIN_PRIOR_RECORDS_FOR_CHURN_GUARD: int = 5

_EPOCH: datetime = datetime(1970, 1, 1, tzinfo=UTC)


def _datetime_to_epoch_ms(dt: datetime) -> int:
    delta = dt - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000 + delta.microseconds // 1_000


def _require_non_blank(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty, non-whitespace string")
    return value


def _normalize_fingerprint_value(value: Any) -> Hashable:
    """Convert a record field value into a type-tagged, hashable fingerprint atom.

    Strings are normalized via ``normalize_key_value`` (Unicode NFC + trim + internal
    whitespace collapse, case-preserving). Type tags guarantee that ``bool`` (``True`` /
    ``False``) never collides with numeric ``1`` / ``0``, while ``int`` and ``float`` values
    with identical numeric value (e.g., ``10`` vs ``10.0``) match just as in
    ``compute_record_diff``.
    """
    if value is None:
        return ("none",)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, int):
        return ("num", value)
    if isinstance(value, float):
        if math.isnan(value):
            return ("float_nan",)
        return ("num", value)
    if isinstance(value, str):
        return ("str", normalize_key_value(value))
    if isinstance(value, list):
        return ("list", tuple(_normalize_fingerprint_value(item) for item in value))
    if isinstance(value, tuple):
        return ("tuple", tuple(_normalize_fingerprint_value(item) for item in value))
    if isinstance(value, dict):
        items = sorted(
            (
                (type(k).__qualname__, str(k), _normalize_fingerprint_value(v))
                for k, v in value.items()
            ),
            key=lambda entry: (entry[0], entry[1]),
        )
        return ("dict", tuple(items))
    return ("other", type(value).__qualname__, repr(value))


def _build_record_fingerprint(
    data: dict[str, Any],
    fingerprint_fields: Sequence[str],
) -> tuple[Hashable, ...]:
    return tuple(
        _normalize_fingerprint_value(data.get(field_name)) for field_name in fingerprint_fields
    )


@dataclass(frozen=True, slots=True)
class AnomalyDecision:
    """Immutable deterministic anomaly and mass-churn quarantine decision for a source run."""

    kind: AnomalyKind
    apply_diff: bool
    events: list[ChangeEvent]
    non_key_match_ratio: float | None
    reason: str


def select_fingerprint_fields(
    schema: RecordSchema,
    record_key: Sequence[str],
) -> list[str]:
    """Select non-key, non-URL fields used for deterministic key-drift fingerprinting.

    Implements architecture spec §3.6:
    - Primary: non-key fields with ``track_changes=True`` and ``type != "url"``.
    - Fallback (if primary is empty): all non-key fields with ``type != "url"``.
    - If still empty, returns ``[]`` so callers treat mass churn as ``bulk_rotation``.
    """
    if isinstance(record_key, (str, bytes)):
        raise TypeError("record_key must be a sequence of field names, not str or bytes")
    if not record_key:
        raise ValueError("record_key must not be empty")

    known_fields = schema.field_map()
    key_set: set[str] = set()
    for field_name in record_key:
        _require_non_blank(field_name, "record_key item")
        if field_name not in known_fields:
            raise ValueError(f"record_key field {field_name!r} is not defined in RecordSchema")
        key_set.add(field_name)

    primary = [
        field.name
        for field in schema.fields
        if field.name not in key_set and field.track_changes and field.type != "url"
    ]
    if primary:
        return primary

    return [
        field.name for field in schema.fields if field.name not in key_set and field.type != "url"
    ]


def evaluate_run_anomaly(
    previous_records: Sequence[Record],
    current_validated: Sequence[tuple[str, dict[str, Any]]],
    diff: DiffOutcome,
    *,
    schema: RecordSchema,
    record_key: Sequence[str],
    expectations: Expectations,
    baseline_established: bool,
    rolling_median_count: float | None,
    source_id: str,
    run_id: str,
    now: datetime,
) -> AnomalyDecision:
    """Evaluate low/zero-record anomalies and deterministic mass-churn quarantine purely in memory.

    Decision order (architecture spec §3.6):
    1. **Low/zero-record anomaly guard:**
       - Zero records when ``can_be_empty=False`` -> ``low_record_suspect`` (skip diff).
       - Zero records when ``can_be_empty=True`` -> allowed (never fails ``min_records`` or
         ``max_drop_ratio``).
       - Non-zero count below ``expectations.min_records`` -> ``low_record_suspect`` (skip diff).
       - Post-baseline non-zero drop ratio exceeding ``expectations.max_drop_ratio`` against
         positive ``rolling_median_count`` -> ``low_record_suspect`` (skip diff).
       - If ``baseline_established=False`` and the run passes above checks -> ``clean``
         (``reason="baseline_ok"``).
    2. **Deterministic mass-churn quarantine:**
       - Triggers iff ``baseline_established``, ``diff.prior_active_count >= 5``, and
         ``diff.churn_ratio > expectations.max_churn_ratio``.
       - Computes multiset fingerprint overlap over
         ``select_fingerprint_fields(schema, record_key)`` between gone prior records
         and new current records.
       - Overlap ``>= 0.5`` -> ``key_drift`` (``apply_diff=False``, 1 quarantined ``incident``
         event).
       - Overlap ``< 0.5`` (or no eligible fingerprint fields) -> ``bulk_rotation``
         (``apply_diff=True``, 1 non-quarantined ``bulk_summary`` event).
    3. **Clean:** ``apply_diff=True`` with a copy of ``diff.change_events``.
    """
    now_utc = validate_utc_datetime(now)
    _require_non_blank(source_id, "source_id")
    _require_non_blank(run_id, "run_id")
    if not isinstance(baseline_established, bool):
        raise TypeError(
            f"baseline_established must be a bool, got {type(baseline_established).__name__}"
        )
    if rolling_median_count is not None:
        if isinstance(rolling_median_count, bool) or not isinstance(
            rolling_median_count, (int, float)
        ):
            raise TypeError(
                "rolling_median_count must be a finite non-negative float or None, "
                f"got {type(rolling_median_count).__name__}"
            )
        if not math.isfinite(rolling_median_count) or rolling_median_count < 0.0:
            raise ValueError(
                f"rolling_median_count must be finite and >= 0, got {rolling_median_count!r}"
            )

    fingerprint_fields = select_fingerprint_fields(schema, record_key)

    prior_by_key: dict[str, Record] = {}
    for prev_record in previous_records:
        if prev_record.record_key in prior_by_key:
            raise ValueError(f"Duplicate record_key {prev_record.record_key!r} in previous_records")
        prior_by_key[prev_record.record_key] = prev_record

    current_by_key: dict[str, dict[str, Any]] = {}
    for key, record_data in current_validated:
        _require_non_blank(key, "record_key")
        if not isinstance(record_data, dict):
            raise TypeError(
                f"Record payload for {key!r} must be a dict, got {type(record_data).__name__}"
            )
        if key in current_by_key:
            raise ValueError(f"Duplicate record_key {key!r} in current_validated")
        current_by_key[key] = record_data

    # 1. Low/zero-record anomaly guard first (spec §3.6 #3).
    count = len(current_by_key)
    if count == 0:
        if not expectations.can_be_empty:
            return AnomalyDecision(
                kind="low_record_suspect",
                apply_diff=False,
                events=[],
                non_key_match_ratio=None,
                reason="zero_records_not_allowed",
            )
    else:
        if count < expectations.min_records:
            return AnomalyDecision(
                kind="low_record_suspect",
                apply_diff=False,
                events=[],
                non_key_match_ratio=None,
                reason=f"record_count ({count}) below min_records ({expectations.min_records})",
            )
        if baseline_established and rolling_median_count is not None and rolling_median_count > 0.0:
            drop_ratio = (rolling_median_count - count) / rolling_median_count
            if drop_ratio > expectations.max_drop_ratio:
                return AnomalyDecision(
                    kind="low_record_suspect",
                    apply_diff=False,
                    events=[],
                    non_key_match_ratio=None,
                    reason=(
                        f"record_count ({count}) dropped by {drop_ratio:.3f} vs "
                        f"rolling_median ({rolling_median_count}), exceeding "
                        f"max_drop_ratio ({expectations.max_drop_ratio})"
                    ),
                )

    if not baseline_established:
        return AnomalyDecision(
            kind="clean",
            apply_diff=True,
            events=list(diff.change_events),
            non_key_match_ratio=None,
            reason="baseline_ok",
        )

    # 2. Deterministic mass-churn quarantine second (spec §3.6 #2).
    if (
        diff.prior_active_count >= MIN_PRIOR_RECORDS_FOR_CHURN_GUARD
        and diff.churn_ratio > expectations.max_churn_ratio
    ):
        missing_gone = [key for key in diff.gone_keys if key not in prior_by_key]
        if missing_gone:
            raise ValueError(
                f"diff.gone_keys contains key(s) absent from previous_records: "
                f"{', '.join(missing_gone)}"
            )
        missing_new = [key for key in diff.new_keys if key not in current_by_key]
        if missing_new:
            raise ValueError(
                f"diff.new_keys contains key(s) absent from current_validated: "
                f"{', '.join(missing_new)}"
            )

        now_ms = _datetime_to_epoch_ms(now_utc)
        if not fingerprint_fields:
            match_ratio = 0.0
            detail = "no non-key non-url fingerprint fields available"
        else:
            gone_counter = Counter(
                _build_record_fingerprint(prior_by_key[key].data, fingerprint_fields)
                for key in diff.gone_keys
            )
            new_counter = Counter(
                _build_record_fingerprint(current_by_key[key], fingerprint_fields)
                for key in diff.new_keys
            )
            matched = sum((gone_counter & new_counter).values())
            match_ratio = matched / max(len(diff.gone_keys), 1)
            detail = (
                f"churn_ratio={diff.churn_ratio:.3f} > max_churn_ratio="
                f"{expectations.max_churn_ratio}, non_key_match_ratio={match_ratio:.3f}"
            )

        if match_ratio >= KEY_DRIFT_MATCH_THRESHOLD:
            incident_event = ChangeEvent(
                event_id=new_ulid(now_ms),
                source_id=source_id,
                run_id=run_id,
                record_key=None,
                kind="incident",
                changed_fields=[],
                before=None,
                after={
                    "reason": "key_drift",
                    "churn_ratio": diff.churn_ratio,
                    "non_key_match_ratio": match_ratio,
                    "new_count": len(diff.new_keys),
                    "gone_count": len(diff.gone_keys),
                },
                quarantined=True,
                created_at=now_utc,
            )
            return AnomalyDecision(
                kind="key_drift",
                apply_diff=False,
                events=[incident_event],
                non_key_match_ratio=match_ratio,
                reason=f"key_drift: {detail}",
            )

        bulk_event = ChangeEvent(
            event_id=new_ulid(now_ms),
            source_id=source_id,
            run_id=run_id,
            record_key=None,
            kind="bulk_summary",
            changed_fields=[],
            before=None,
            after={
                "reason": "bulk_rotation",
                "churn_ratio": diff.churn_ratio,
                "non_key_match_ratio": match_ratio,
                "new_count": len(diff.new_keys),
                "gone_count": len(diff.gone_keys),
                "changed_count": len(diff.changed_keys),
            },
            quarantined=False,
            created_at=now_utc,
        )
        return AnomalyDecision(
            kind="bulk_rotation",
            apply_diff=True,
            events=[bulk_event],
            non_key_match_ratio=match_ratio,
            reason=f"bulk_rotation: {detail}",
        )

    # 3. Clean run.
    return AnomalyDecision(
        kind="clean",
        apply_diff=True,
        events=list(diff.change_events),
        non_key_match_ratio=None,
        reason="ok",
    )


__all__ = [
    "KEY_DRIFT_MATCH_THRESHOLD",
    "MIN_PRIOR_RECORDS_FOR_CHURN_GUARD",
    "AnomalyDecision",
    "AnomalyKind",
    "evaluate_run_anomaly",
    "select_fingerprint_fields",
]
