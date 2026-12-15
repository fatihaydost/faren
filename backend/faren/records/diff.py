"""Pure deterministic record diff engine (baseline silence, track_changes, gone semantics)."""

from __future__ import annotations

import copy
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from faren.ids import new_ulid
from faren.radar.models import ChangeEvent
from faren.records.models import Record, RecordSchema
from faren.time import validate_utc_datetime

_EPOCH: datetime = datetime(1970, 1, 1, tzinfo=UTC)


def _datetime_to_epoch_ms(dt: datetime) -> int:
    delta = dt - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000 + delta.microseconds // 1_000


def _require_non_blank(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty, non-whitespace string")
    return value


def _values_equal(left: Any, right: Any) -> bool:
    """Compare JSON-like field values without Python's bool/int equality trap."""
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, dict) and isinstance(right, dict):
        if left.keys() != right.keys():
            return False
        return all(_values_equal(left[k], right[k]) for k in left)
    if isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            return False
        return all(_values_equal(a, b) for a, b in zip(left, right, strict=True))
    return bool(left == right)


@dataclass(frozen=True, slots=True)
class DiffOutcome:
    """Immutable deterministic diff outcome produced for a single validated record batch."""

    is_baseline: bool
    next_records: list[Record]
    change_events: list[ChangeEvent]
    new_keys: list[str]
    changed_keys: list[str]
    gone_keys: list[str]
    prior_active_count: int
    churn_ratio: float
    key_overlap: float | None


def compute_record_diff(
    previous_records: Sequence[Record],
    current_validated: Sequence[tuple[str, dict[str, Any]]],
    *,
    schema: RecordSchema,
    source_id: str,
    run_id: str,
    now: datetime,
    baseline_established: bool,
    alert_on_gone: bool = False,
) -> DiffOutcome:
    """Compute next persisted records, change events, and churn/overlap metrics purely in memory.

    Semantics (architecture spec §3.5):
    - Naive ``now`` is rejected; timezone-aware timestamps are normalized to UTC.
    - Duplicate keys in ``previous_records`` or ``current_validated`` raise ``ValueError``.
    - On a baseline run (``baseline_established=False``), all validated records become ``active``
      with ``first_seen = last_seen = now_utc`` and zero change events are emitted.
    - On subsequent runs (``baseline_established=True``):
      - Active records present again preserve ``first_seen``, update
        ``last_seen = max(now_utc, prev.last_seen)`` (monotonic across backwards NTP clock steps),
        and emit ``kind="changed"`` only when at least one ``track_changes=True`` schema field
        changed; untracked fields update silently.
      - New keys emit ``kind="new"``; previously ``gone`` keys returning to active preserve
        their original ``first_seen`` while updating ``last_seen = max(now_utc, prev.last_seen)``
        and ``data``.
      - Missing active keys transition to ``status="gone"`` preserving original ``first_seen``
        and ``last_seen``, emitting ``kind="gone"`` only when ``alert_on_gone=True``.
      - Already-``gone`` keys remaining absent are preserved unchanged with zero events.
    """
    now_utc = validate_utc_datetime(now)
    _require_non_blank(source_id, "source_id")
    _require_non_blank(run_id, "run_id")
    if not isinstance(baseline_established, bool):
        raise TypeError(
            f"baseline_established must be a bool, got {type(baseline_established).__name__}"
        )
    if not isinstance(alert_on_gone, bool):
        raise TypeError(f"alert_on_gone must be a bool, got {type(alert_on_gone).__name__}")

    prior_all: dict[str, Record] = {}
    for prev_record in previous_records:
        if prev_record.record_key in prior_all:
            raise ValueError(f"Duplicate record_key {prev_record.record_key!r} in previous_records")
        prior_all[prev_record.record_key] = prev_record

    current_map: dict[str, dict[str, Any]] = {}
    current_position: dict[str, int] = {}
    for record_key, record_data in current_validated:
        _require_non_blank(record_key, "record_key")
        if not isinstance(record_data, dict):
            raise TypeError(
                f"Record payload for {record_key!r} must be a dict, "
                f"got {type(record_data).__name__}"
            )
        if record_key in current_map:
            raise ValueError(f"Duplicate record_key {record_key!r} in current_validated")
        current_map[record_key] = record_data
        current_position[record_key] = len(current_position)

    if not baseline_established:
        baseline_records = [
            Record(
                record_key=key,
                data=copy.deepcopy(current_map[key]),
                status="active",
                first_seen=now_utc,
                last_seen=now_utc,
                position=current_position[key],
            )
            for key in sorted(current_map)
        ]
        return DiffOutcome(
            is_baseline=True,
            next_records=baseline_records,
            change_events=[],
            new_keys=[],
            changed_keys=[],
            gone_keys=[],
            prior_active_count=0,
            churn_ratio=0.0,
            key_overlap=None,
        )

    prior_active: dict[str, Record] = {
        key: rec for key, rec in prior_all.items() if rec.status == "active"
    }
    prior_active_count = len(prior_active)
    tracked_fields = sorted(field.name for field in schema.fields if field.track_changes)
    now_ms = _datetime_to_epoch_ms(now_utc)

    next_records: list[Record] = []
    change_events: list[ChangeEvent] = []
    new_keys: list[str] = []
    changed_keys: list[str] = []
    gone_keys: list[str] = []

    for key in sorted(prior_all.keys() | current_map.keys()):
        if key in current_map:
            curr_data = current_map[key]
            if key in prior_active:
                prev = prior_active[key]
                effective_now = max(now_utc, prev.last_seen)
                next_records.append(
                    Record(
                        record_key=key,
                        data=copy.deepcopy(curr_data),
                        status="active",
                        first_seen=prev.first_seen,
                        last_seen=effective_now,
                        position=current_position[key],
                    )
                )
                changed_fields = [
                    field_name
                    for field_name in tracked_fields
                    if not _values_equal(prev.data.get(field_name), curr_data.get(field_name))
                ]
                if changed_fields:
                    changed_keys.append(key)
                    change_events.append(
                        ChangeEvent(
                            event_id=new_ulid(now_ms),
                            source_id=source_id,
                            run_id=run_id,
                            record_key=key,
                            kind="changed",
                            changed_fields=changed_fields,
                            before=copy.deepcopy(prev.data),
                            after=copy.deepcopy(curr_data),
                            quarantined=False,
                            created_at=now_utc,
                        )
                    )
            else:
                prev_gone = prior_all.get(key)
                first_seen = prev_gone.first_seen if prev_gone is not None else now_utc
                effective_now = (
                    max(now_utc, prev_gone.last_seen) if prev_gone is not None else now_utc
                )
                next_records.append(
                    Record(
                        record_key=key,
                        data=copy.deepcopy(curr_data),
                        status="active",
                        first_seen=first_seen,
                        last_seen=effective_now,
                        position=current_position[key],
                    )
                )
                new_keys.append(key)
                change_events.append(
                    ChangeEvent(
                        event_id=new_ulid(now_ms),
                        source_id=source_id,
                        run_id=run_id,
                        record_key=key,
                        kind="new",
                        changed_fields=[],
                        before=None,
                        after=copy.deepcopy(curr_data),
                        quarantined=False,
                        created_at=now_utc,
                    )
                )
        elif key in prior_active:
            prev = prior_active[key]
            next_records.append(
                Record(
                    record_key=key,
                    data=copy.deepcopy(prev.data),
                    status="gone",
                    first_seen=prev.first_seen,
                    last_seen=prev.last_seen,
                    position=prev.position,
                )
            )
            gone_keys.append(key)
            if alert_on_gone:
                change_events.append(
                    ChangeEvent(
                        event_id=new_ulid(now_ms),
                        source_id=source_id,
                        run_id=run_id,
                        record_key=key,
                        kind="gone",
                        changed_fields=[],
                        before=copy.deepcopy(prev.data),
                        after=None,
                        quarantined=False,
                        created_at=now_utc,
                    )
                )
        else:
            prev_gone = prior_all[key]
            next_records.append(
                Record(
                    record_key=key,
                    data=copy.deepcopy(prev_gone.data),
                    status="gone",
                    first_seen=prev_gone.first_seen,
                    last_seen=prev_gone.last_seen,
                    position=prev_gone.position,
                )
            )

    if prior_active_count > 0:
        churn_ratio = min(len(new_keys), len(gone_keys)) / prior_active_count
        overlap_count = len(prior_active.keys() & current_map.keys())
        key_overlap: float | None = overlap_count / prior_active_count
    else:
        churn_ratio = 0.0
        key_overlap = None

    return DiffOutcome(
        is_baseline=False,
        next_records=next_records,
        change_events=change_events,
        new_keys=new_keys,
        changed_keys=changed_keys,
        gone_keys=gone_keys,
        prior_active_count=prior_active_count,
        churn_ratio=churn_ratio,
        key_overlap=key_overlap,
    )


__all__ = [
    "DiffOutcome",
    "compute_record_diff",
]
