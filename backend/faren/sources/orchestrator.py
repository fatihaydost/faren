"""Crash-safe single-source M1 run orchestrator with commit-before-publish SSE ordering."""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import statistics
from collections.abc import Callable, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from faren.events import (
    EventPublisher,
    ExtractEventStatus,
    SSEEvent,
    make_diff_computed_event,
    make_extract_completed_event,
    make_fetch_completed_event,
    make_health_changed_event,
    make_run_finished_event,
    make_run_started_event,
)
from faren.fetch.http_fetcher import FetchedDocument, FetchError
from faren.ids import new_ulid
from faren.radar.models import ChangeEvent, HealthMetrics, HealthState, RunResult, RunStatus
from faren.records.diff import DiffOutcome, compute_record_diff
from faren.records.models import RecordSchema, validate_record_batch
from faren.records.quarantine import AnomalyDecision, AnomalyKind, evaluate_run_anomaly
from faren.sandbox.base import SandboxRequest, SandboxRunner, SandboxStatus
from faren.sources.health import (
    DEFAULT_SUSPECT_ESCALATION_THRESHOLD,
    HealthTransition,
    M1RunOutcome,
    compute_next_health,
)
from faren.sources.models import FetchPlan, SnapshotBundle, SourceSpec
from faren.storage.db import Database
from faren.storage.repositories import (
    ChangeEventRepository,
    RecordRepository,
    RunRepository,
    RunRow,
    SnapshotRepository,
    SourceRepository,
    SourceRow,
    SourceSpecRepository,
)
from faren.time import validate_utc_datetime

logger = logging.getLogger(__name__)

_EPOCH: datetime = datetime(1970, 1, 1, tzinfo=UTC)
_ROLLING_MEDIAN_WINDOW: int = 10
_MAX_ERROR_SUMMARY_CHARS: int = 300
_TRACEBACK_FRAME_RE: re.Pattern[str] = re.compile(r'^\s*File\s+"[^"]+",\s+line\s+\d+')
_CARET_LINE_RE: re.Pattern[str] = re.compile(r"^[~^\s]+$")
_URL_OR_HOST_PATH_RE: re.Pattern[str] = re.compile(
    r"(?P<url>https?://[^\s'\"<>]+)"
    r"|(?P<winpath>[A-Za-z]:\\(?:[^\s'\"<>\\]+\\)*[^\s'\"<>\\]+)"
    r"|(?P<posixpath>(?<![A-Za-z0-9_<:/])/(?:[A-Za-z0-9_.+-]+/)+[A-Za-z0-9_.+-]*)"
)
_TRACEBACK_BANNER_PREFIXES: tuple[str, ...] = (
    "Traceback (most recent call last):",
    "During handling of the above exception, another exception occurred:",
    "The above exception was the direct cause of the following exception:",
)


class SourceNotFoundError(Exception):
    """Raised when a requested source (or its active SourceSpec) does not exist."""

    def __init__(self, source_id: str, message: str | None = None) -> None:
        self.source_id = source_id
        super().__init__(message or f"Source not found: {source_id!r}")


class RunAlreadyInProgressError(Exception):
    """Raised when an overlapping run is triggered while a source already has a run in flight."""

    def __init__(self, source_id: str, message: str | None = None) -> None:
        self.source_id = source_id
        super().__init__(message or f"Run already in progress for source {source_id!r}")


@runtime_checkable
class FetcherProtocol(Protocol):
    """Async fetcher boundary satisfied by ``Tier1HttpFetcher`` and test doubles."""

    async def fetch_plan(self, plan: FetchPlan) -> list[FetchedDocument]:
        """Execute a declarative ``FetchPlan`` and return fetched documents."""
        ...


@runtime_checkable
class SnapshotStoreProtocol(Protocol):
    """Snapshot storage boundary satisfied by ``SnapshotStore`` and test doubles."""

    def save_bundle(
        self,
        source_id: str,
        documents: Sequence[FetchedDocument],
        *,
        fetched_at: datetime,
        bundle_id: str | None = None,
    ) -> SnapshotBundle:
        """Persist fetched documents on disk and return their immutable ``SnapshotBundle``."""
        ...

    def prune_source_db(
        self,
        conn: sqlite3.Connection,
        source_id: str,
        *,
        now: datetime,
        protected_bundle_ids: AbstractSet[str] = frozenset(),
    ) -> list[str]:
        """Delete expired snapshot rows inside the caller-owned SQLite transaction."""
        ...

    def cleanup_pruned_and_orphan_files(
        self,
        source_id: str,
        pruned_bundle_ids: Sequence[str],
        remaining_bundle_ids: AbstractSet[str],
    ) -> list[str]:
        """Unlink pruned bundle directories and sweep orphan dirs strictly after DB commit."""
        ...


@dataclass(frozen=True, slots=True)
class _ExtractErrorCommit:
    updated_source: SourceRow
    final_run: RunRow
    transition: HealthTransition


@dataclass(frozen=True, slots=True)
class _Stage5Commit:
    updated_source: SourceRow
    final_run: RunRow
    diff: DiffOutcome
    decision: AnomalyDecision
    transition: HealthTransition
    run_status: RunStatus
    changes_detected: int


def _datetime_to_epoch_ms(dt: datetime) -> int:
    delta = dt - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000 + delta.microseconds // 1_000


def _compute_required_fill_rate(
    validated_records: Sequence[tuple[str, dict[str, Any]]],
    schema: RecordSchema,
    *,
    total_raw_count: int,
    fallback_fill_rate: float,
) -> float:
    denominator_records = max(total_raw_count, len(validated_records))
    if denominator_records == 0 or not validated_records:
        return 0.0
    required_fields = [field.name for field in schema.fields if field.required]
    if not required_fields:
        return fallback_fill_rate
    filled = 0
    for _, data in validated_records:
        for field_name in required_fields:
            value = data.get(field_name)
            if value is not None and (not isinstance(value, str) or bool(value.strip())):
                filled += 1
    return filled / (denominator_records * len(required_fields))


def _map_sandbox_status_to_extract_event(status: SandboxStatus) -> ExtractEventStatus:
    if status == "timeout":
        return "timeout"
    if status == "validation_error":
        return "validation_error"
    return "extractor_error"


def _map_anomaly_to_health_outcome(kind: AnomalyKind) -> M1RunOutcome:
    if kind == "clean":
        return "healthy_run"
    return kind


def _map_stage5_run_status(kind: AnomalyKind, next_state: HealthState) -> RunStatus:
    if next_state == "needs_attention":
        return "needs_attention"
    if kind in ("clean", "bulk_rotation"):
        return "ok"
    return "quarantined"


def _redact_host_paths(text: str) -> str:
    """Redact POSIX and Windows host filesystem paths while keeping http(s) URLs intact."""

    def _replace(match: re.Match[str]) -> str:
        url = match.group("url")
        if url is not None:
            return url
        return "<path>"

    return _URL_OR_HOST_PATH_RE.sub(_replace, text)


def _truncate_error_summary(text: str) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= _MAX_ERROR_SUMMARY_CHARS:
        return collapsed
    return collapsed[: _MAX_ERROR_SUMMARY_CHARS - 3].rstrip() + "..."


def _extract_safe_stderr_summary(stderr_tail: str, *, fallback: str) -> str:
    """Extract a single-line safe summary from sandbox stderr without tracebacks or host paths."""
    if not stderr_tail or not stderr_tail.strip():
        return fallback

    candidate_lines: list[str] = []
    in_frame = False
    for raw_line in stderr_tail.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        if any(stripped.startswith(prefix) for prefix in _TRACEBACK_BANNER_PREFIXES):
            in_frame = False
            continue
        if _TRACEBACK_FRAME_RE.match(raw_line) is not None:
            in_frame = True
            continue
        if in_frame and (raw_line[0].isspace() or _CARET_LINE_RE.fullmatch(stripped) is not None):
            continue
        in_frame = False
        if _CARET_LINE_RE.fullmatch(stripped) is not None:
            continue
        candidate_lines.append(stripped)

    if not candidate_lines:
        return fallback

    summary = _truncate_error_summary(_redact_host_paths(candidate_lines[-1]))
    if not summary or summary.lower().startswith("traceback"):
        return fallback
    return summary


def _summarize_sandbox_error(status: str, stderr_tail: str) -> str:
    """Extract a single-line safe summary from sandbox stderr without tracebacks or host paths."""
    return _extract_safe_stderr_summary(
        stderr_tail,
        fallback=f"Extractor failed with status={status}",
    )


def _format_sandbox_unavailable_error(stderr_tail: str) -> str:
    """Format a bounded single-line ``sandbox_unavailable: <detail>`` error message."""
    fallback = "Docker sandbox is unavailable"
    detail = _extract_safe_stderr_summary(stderr_tail, fallback=fallback)
    if detail.lower().startswith("sandbox_unavailable:"):
        detail = detail[len("sandbox_unavailable:") :].strip() or fallback
    return _truncate_error_summary(f"sandbox_unavailable: {detail}")


def _format_exception_message(exc: BaseException) -> str:
    detail = str(exc).strip()
    raw = f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__
    return _truncate_error_summary(_redact_host_paths(raw))


class SourceRunOrchestrator:
    """Single-source M1 pipeline orchestrator with strict commit-before-publish SSE ordering.

    Invariants:
    - Per-source non-blocking ``asyncio.Lock`` rejects overlapping runs with
      ``RunAlreadyInProgressError`` instead of interleaving diffs.
    - Every SSE event is published strictly AFTER its owning ``await db.run(...)`` commits.
    - Any unhandled exception after persisting ``runs(status="running")`` finalizes the row to
      ``status="interrupted"`` in SQLite, publishes terminal ``run.finished(status="interrupted")``
      post-commit, releases the per-source lock, and re-raises.
    - M1a NEVER accesses or invokes ``llm`` (verifiable via ``ForbiddenLLM``).
    """

    def __init__(
        self,
        db: Database,
        fetcher: FetcherProtocol,
        snapshot_store: SnapshotStoreProtocol,
        sandbox_runner: SandboxRunner,
        event_publisher: EventPublisher,
        *,
        llm: Any = None,
        clock: Callable[[], datetime] | None = None,
        suspect_escalation_threshold: int = DEFAULT_SUSPECT_ESCALATION_THRESHOLD,
        alert_on_gone: bool = False,
        radar_id: str | None = None,
    ) -> None:
        if (
            isinstance(suspect_escalation_threshold, bool)
            or not isinstance(suspect_escalation_threshold, int)
            or suspect_escalation_threshold < 1
        ):
            raise ValueError(
                "suspect_escalation_threshold must be an integer >= 1, "
                f"got {suspect_escalation_threshold!r}"
            )
        if not isinstance(alert_on_gone, bool):
            raise TypeError(f"alert_on_gone must be a bool, got {type(alert_on_gone).__name__}")
        if radar_id is not None and not radar_id.strip():
            raise ValueError("radar_id must not be empty or whitespace-only")

        self._db = db
        self._fetcher = fetcher
        self._snapshot_store = snapshot_store
        self._sandbox_runner = sandbox_runner
        self._event_publisher = event_publisher
        self._llm = llm
        self._custom_clock = clock is not None
        self._clock: Callable[[], datetime] = (
            clock if clock is not None else lambda: datetime.now(UTC)
        )
        self._suspect_escalation_threshold = suspect_escalation_threshold
        self._alert_on_gone = alert_on_gone
        self._radar_id = radar_id
        self._locks: dict[str, asyncio.Lock] = {}

    def _now(self) -> datetime:
        return validate_utc_datetime(self._clock())

    def _effective_finished_at(self, started_at: datetime) -> datetime:
        now = self._now()
        return now if now >= started_at else started_at

    @staticmethod
    def _duration_ms(started_at: datetime, finished_at: datetime) -> float:
        return max(0.0, (finished_at - started_at).total_seconds() * 1000.0)

    def _new_id(self, ts: datetime) -> str:
        if self._custom_clock:
            return new_ulid(_datetime_to_epoch_ms(ts))
        return new_ulid()

    def _safe_publish(self, event: SSEEvent) -> None:
        """Publish an SSE event defensively so publisher errors never corrupt committed runs."""
        try:
            self._event_publisher.publish(event)
        except Exception:
            logger.warning(
                "Failed to publish SSE event %s for run %s (source %s)",
                event.type,
                event.run_id,
                event.source_id,
                exc_info=True,
            )

    async def run_source(self, source_id: str) -> RunResult:
        """Execute a full crash-safe monitoring run for ``source_id`` and return ``RunResult``."""
        lock = self._locks.setdefault(source_id, asyncio.Lock())
        if lock.locked():
            raise RunAlreadyInProgressError(source_id)

        try:
            async with lock:
                return await self._execute_locked_run(source_id)
        finally:
            if self._locks.get(source_id) is lock and not lock.locked():
                self._locks.pop(source_id, None)

    async def _execute_locked_run(self, source_id: str) -> RunResult:
        started_at = self._now()
        run_id = self._new_id(started_at)

        # Stage 1: Load source + active spec, insert initial runs(status="running") -> COMMIT.
        def _start_run(conn: sqlite3.Connection) -> tuple[SourceRow, SourceSpec]:
            source_row = SourceRepository.get(conn, source_id)
            if source_row is None:
                raise SourceNotFoundError(source_id)
            active_spec = SourceSpecRepository.get_active(conn, source_id)
            if active_spec is None:
                raise SourceNotFoundError(
                    source_id,
                    f"Active SourceSpec (version {source_row.active_spec_version}) not found "
                    f"for source {source_id!r}",
                )
            initial_run = RunRow(
                run_id=run_id,
                source_id=source_row.source_id,
                spec_version=active_spec.version,
                status="running",
                started_at=started_at,
            )
            RunRepository.insert(conn, initial_run)
            return source_row, active_spec

        source, spec = await self._db.run(_start_run)

        run_finalized = False
        try:
            # Post-commit SSE: run.started
            self._safe_publish(
                make_run_started_event(
                    source.source_id,
                    run_id,
                    spec_version=spec.version,
                    trigger="manual",
                    radar_id=self._radar_id,
                    now=started_at,
                )
            )

            # Stage 2: Fetch via FetcherProtocol; on FetchError commit & exit without health drift.
            try:
                documents = await self._fetcher.fetch_plan(spec.fetch_plan)
            except FetchError as fetch_err:
                finished_at = self._effective_finished_at(started_at)
                duration_ms = self._duration_ms(started_at, finished_at)
                error_message = str(fetch_err).strip() or fetch_err.code

                def _commit_fetch_error(conn: sqlite3.Connection) -> tuple[SourceRow, RunRow]:
                    current_source = SourceRepository.get(conn, source.source_id)
                    if current_source is None:
                        raise SourceNotFoundError(source.source_id)
                    # Delegate through health state machine to guarantee fetch_error preserves
                    # state against the latest persisted source row.
                    fetch_transition = compute_next_health(
                        current_source.health_state,
                        current_source.consecutive_suspect_runs,
                        outcome="fetch_error",
                        suspect_escalation_threshold=self._suspect_escalation_threshold,
                    )
                    updated_source = current_source.model_copy(
                        update={
                            "health_state": fetch_transition.next_state,
                            "consecutive_suspect_runs": fetch_transition.next_consecutive_suspect,
                            "last_run_at": finished_at,
                            "updated_at": max(
                                finished_at,
                                current_source.created_at,
                                current_source.updated_at,
                            ),
                        }
                    )
                    SourceRepository.update(conn, updated_source)
                    final_run = RunRow(
                        run_id=run_id,
                        source_id=current_source.source_id,
                        spec_version=spec.version,
                        status="fetch_error",
                        started_at=started_at,
                        finished_at=finished_at,
                        duration_ms=duration_ms,
                        records_extracted=0,
                        changes_detected=0,
                        llm_calls=0,
                        total_tokens=0,
                        health_metrics=None,
                        error_message=error_message,
                    )
                    RunRepository.update(conn, final_run)
                    return updated_source, final_run

                updated_source, final_run = await self._db.run(_commit_fetch_error)
                run_finalized = True

                # Post-commit SSE: fetch.completed(fetch_error) + run.finished(fetch_error)
                self._safe_publish(
                    make_fetch_completed_event(
                        source.source_id,
                        run_id,
                        status="fetch_error",
                        document_count=0,
                        bundle_id=None,
                        error_code=fetch_err.code,
                        radar_id=self._radar_id,
                        now=finished_at,
                    )
                )
                self._safe_publish(
                    make_run_finished_event(
                        source.source_id,
                        run_id,
                        status="fetch_error",
                        records_extracted=0,
                        changes_detected=0,
                        health_state=updated_source.health_state,
                        is_stale=updated_source.is_stale,
                        duration_ms=duration_ms,
                        radar_id=self._radar_id,
                        now=finished_at,
                    )
                )
                return final_run.to_run_result()

            # Stage 3: Save snapshot bytes to disk + insert SnapshotRow -> COMMIT -> publish.
            fetched_at = self._effective_finished_at(started_at)
            bundle = await asyncio.to_thread(
                self._snapshot_store.save_bundle,
                source.source_id,
                documents,
                fetched_at=fetched_at,
            )
            await self._db.run(lambda conn: SnapshotRepository.insert(conn, bundle))

            self._safe_publish(
                make_fetch_completed_event(
                    source.source_id,
                    run_id,
                    status="ok",
                    document_count=len(bundle.documents),
                    bundle_id=bundle.bundle_id,
                    error_code=None,
                    radar_id=self._radar_id,
                    now=fetched_at,
                )
            )

            # Stage 4: Execute SandboxRunner + schema validation.
            sandbox_request = SandboxRequest(
                run_id=run_id,
                extractor=spec.extractor,
                snapshot=bundle,
            )
            sandbox_result = await self._sandbox_runner.run(sandbox_request)

            # Infrastructure outage (Docker daemon/image missing) MUST NOT trigger source drift.
            if sandbox_result.status == "sandbox_unavailable":
                if sandbox_result.stderr_tail.strip():
                    logger.warning(
                        "Sandbox unavailable for source %s (run %s, exit_code=%s):\n%s",
                        source.source_id,
                        run_id,
                        sandbox_result.exit_code,
                        sandbox_result.stderr_tail,
                    )
                finished_at = self._effective_finished_at(started_at)
                duration_ms = self._duration_ms(started_at, finished_at)
                unavailable_error = _format_sandbox_unavailable_error(sandbox_result.stderr_tail)

                def _commit_sandbox_unavailable(
                    conn: sqlite3.Connection,
                ) -> tuple[SourceRow, RunRow]:
                    current_source = SourceRepository.get(conn, source.source_id)
                    if current_source is None:
                        raise SourceNotFoundError(source.source_id)
                    unavailable_transition = compute_next_health(
                        current_source.health_state,
                        current_source.consecutive_suspect_runs,
                        outcome="fetch_error",
                        suspect_escalation_threshold=self._suspect_escalation_threshold,
                    )
                    updated_source = current_source.model_copy(
                        update={
                            "health_state": unavailable_transition.next_state,
                            "consecutive_suspect_runs": (
                                unavailable_transition.next_consecutive_suspect
                            ),
                            "last_run_at": finished_at,
                            "updated_at": max(
                                finished_at,
                                current_source.created_at,
                                current_source.updated_at,
                            ),
                        }
                    )
                    SourceRepository.update(conn, updated_source)
                    final_run = RunRow(
                        run_id=run_id,
                        source_id=current_source.source_id,
                        spec_version=spec.version,
                        status="interrupted",
                        started_at=started_at,
                        finished_at=finished_at,
                        duration_ms=duration_ms,
                        records_extracted=0,
                        changes_detected=0,
                        llm_calls=0,
                        total_tokens=0,
                        health_metrics=None,
                        error_message=unavailable_error,
                    )
                    RunRepository.update(conn, final_run)
                    return updated_source, final_run

                updated_source, final_run = await self._db.run(_commit_sandbox_unavailable)
                run_finalized = True

                # Post-commit SSE: terminal run.finished(interrupted) without extract.completed
                # or health.changed.
                self._safe_publish(
                    make_run_finished_event(
                        source.source_id,
                        run_id,
                        status="interrupted",
                        records_extracted=0,
                        changes_detected=0,
                        health_state=updated_source.health_state,
                        is_stale=updated_source.is_stale,
                        duration_ms=duration_ms,
                        radar_id=self._radar_id,
                        now=finished_at,
                    )
                )
                await self._best_effort_prune(
                    source.source_id,
                    now=finished_at,
                    last_healthy_bundle_id=updated_source.last_healthy_bundle_id,
                )
                return final_run.to_run_result()

            extract_failure_status: ExtractEventStatus | None = None
            extract_error_detail: str = ""
            validated_records: list[tuple[str, dict[str, Any]]] = []
            fill_rate: float = 0.0

            if sandbox_result.status != "ok":
                if sandbox_result.stderr_tail.strip():
                    logger.warning(
                        "Sandbox execution failed for source %s (run %s, status=%s, "
                        "exit_code=%s):\n%s",
                        source.source_id,
                        run_id,
                        sandbox_result.status,
                        sandbox_result.exit_code,
                        sandbox_result.stderr_tail,
                    )
                extract_failure_status = _map_sandbox_status_to_extract_event(sandbox_result.status)
                extract_error_detail = _summarize_sandbox_error(
                    sandbox_result.status,
                    sandbox_result.stderr_tail,
                )
            else:
                validated_records, fill_rate, validation_errors = validate_record_batch(
                    sandbox_result.records,
                    spec.record_schema,
                    spec.record_key,
                )
                if validation_errors:
                    extract_failure_status = "validation_error"
                    extract_error_detail = "; ".join(validation_errors)

            if extract_failure_status is not None:
                finished_at = self._effective_finished_at(started_at)
                duration_ms = self._duration_ms(started_at, finished_at)
                extract_record_count = len(validated_records)
                required_fill_rate = _compute_required_fill_rate(
                    validated_records,
                    spec.record_schema,
                    total_raw_count=len(sandbox_result.records),
                    fallback_fill_rate=fill_rate,
                )

                def _commit_extract_error(conn: sqlite3.Connection) -> _ExtractErrorCommit:
                    current_source = SourceRepository.get(conn, source.source_id)
                    if current_source is None:
                        raise SourceNotFoundError(source.source_id)
                    recent_counts = RunRepository.recent_healthy_record_counts(
                        conn, current_source.source_id, limit=_ROLLING_MEDIAN_WINDOW
                    )
                    rolling_median = (
                        float(statistics.median(recent_counts)) if recent_counts else None
                    )
                    transition = compute_next_health(
                        current_source.health_state,
                        current_source.consecutive_suspect_runs,
                        outcome="extract_error",
                        suspect_escalation_threshold=self._suspect_escalation_threshold,
                    )
                    run_status: RunStatus = (
                        "needs_attention"
                        if transition.next_state == "needs_attention"
                        else "extract_error"
                    )
                    if transition.emit_escalation_event:
                        escalation_event = ChangeEvent(
                            event_id=self._new_id(finished_at),
                            source_id=current_source.source_id,
                            run_id=run_id,
                            record_key=None,
                            kind="incident",
                            changed_fields=[],
                            before=None,
                            after={
                                "reason": "consecutive_suspect_escalation",
                                "consecutive_suspect_runs": transition.next_consecutive_suspect,
                                "detail": extract_error_detail,
                            },
                            quarantined=True,
                            created_at=finished_at,
                        )
                        ChangeEventRepository.insert_many(conn, [escalation_event])

                    updated_source = current_source.model_copy(
                        update={
                            "health_state": transition.next_state,
                            "consecutive_suspect_runs": transition.next_consecutive_suspect,
                            "last_run_at": finished_at,
                            "updated_at": max(
                                finished_at,
                                current_source.created_at,
                                current_source.updated_at,
                            ),
                        }
                    )
                    SourceRepository.update(conn, updated_source)

                    health_metrics = HealthMetrics(
                        record_count=extract_record_count,
                        rolling_median=rolling_median,
                        key_overlap=None,
                        required_fill_rate=required_fill_rate,
                        dom_fingerprint=None,
                        health_state=transition.next_state,
                        graduation_state=updated_source.graduation_state,
                    )
                    final_run = RunRow(
                        run_id=run_id,
                        source_id=current_source.source_id,
                        spec_version=spec.version,
                        status=run_status,
                        started_at=started_at,
                        finished_at=finished_at,
                        duration_ms=duration_ms,
                        records_extracted=0,
                        changes_detected=0,
                        llm_calls=0,
                        total_tokens=0,
                        health_metrics=health_metrics,
                        error_message=extract_error_detail,
                    )
                    RunRepository.update(conn, final_run)
                    return _ExtractErrorCommit(
                        updated_source=updated_source,
                        final_run=final_run,
                        transition=transition,
                    )

                err_commit = await self._db.run(_commit_extract_error)
                run_finalized = True

                # Post-commit SSE: extract.completed, optional health.changed, run.finished
                self._safe_publish(
                    make_extract_completed_event(
                        source.source_id,
                        run_id,
                        status=extract_failure_status,
                        record_count=extract_record_count,
                        fill_rate=fill_rate,
                        radar_id=self._radar_id,
                        now=finished_at,
                    )
                )
                if err_commit.transition.state_changed:
                    self._safe_publish(
                        make_health_changed_event(
                            source.source_id,
                            run_id,
                            previous_state=err_commit.transition.previous_state,
                            new_state=err_commit.transition.next_state,
                            reason=err_commit.transition.reason,
                            consecutive_suspect_runs=err_commit.transition.next_consecutive_suspect,
                            radar_id=self._radar_id,
                            now=finished_at,
                        )
                    )
                err_run_result = err_commit.final_run.to_run_result()
                self._safe_publish(
                    make_run_finished_event(
                        source.source_id,
                        run_id,
                        status=err_run_result.status,
                        records_extracted=0,
                        changes_detected=0,
                        health_state=err_commit.transition.next_state,
                        is_stale=err_commit.transition.is_stale,
                        duration_ms=duration_ms,
                        radar_id=self._radar_id,
                        now=finished_at,
                    )
                )
                await self._best_effort_prune(
                    source.source_id,
                    now=finished_at,
                    last_healthy_bundle_id=err_commit.updated_source.last_healthy_bundle_id,
                )
                return err_run_result

            # Stage 5: Diff + anomaly/quarantine + health transition in ONE atomic transaction.
            finished_at = self._effective_finished_at(started_at)
            duration_ms = self._duration_ms(started_at, finished_at)
            required_fill_rate = _compute_required_fill_rate(
                validated_records,
                spec.record_schema,
                total_raw_count=len(sandbox_result.records),
                fallback_fill_rate=fill_rate,
            )

            def _commit_stage5(conn: sqlite3.Connection) -> _Stage5Commit:
                current_source = SourceRepository.get(conn, source.source_id)
                if current_source is None:
                    raise SourceNotFoundError(source.source_id)
                previous_records = RecordRepository.list_all(
                    conn, current_source.source_id, status="all"
                )
                recent_counts = RunRepository.recent_healthy_record_counts(
                    conn, current_source.source_id, limit=_ROLLING_MEDIAN_WINDOW
                )
                rolling_median = float(statistics.median(recent_counts)) if recent_counts else None

                diff = compute_record_diff(
                    previous_records,
                    validated_records,
                    schema=spec.record_schema,
                    source_id=current_source.source_id,
                    run_id=run_id,
                    now=finished_at,
                    baseline_established=current_source.baseline_established,
                    alert_on_gone=self._alert_on_gone,
                )
                decision = evaluate_run_anomaly(
                    previous_records,
                    validated_records,
                    diff,
                    schema=spec.record_schema,
                    record_key=spec.record_key,
                    expectations=spec.expectations,
                    baseline_established=current_source.baseline_established,
                    rolling_median_count=rolling_median,
                    source_id=current_source.source_id,
                    run_id=run_id,
                    now=finished_at,
                )
                outcome = _map_anomaly_to_health_outcome(decision.kind)
                transition = compute_next_health(
                    current_source.health_state,
                    current_source.consecutive_suspect_runs,
                    outcome=outcome,
                    suspect_escalation_threshold=self._suspect_escalation_threshold,
                )
                run_status = _map_stage5_run_status(decision.kind, transition.next_state)

                events_to_persist: list[ChangeEvent]
                if decision.kind == "key_drift":
                    events_to_persist = (
                        list(decision.events) if transition.emit_escalation_event else []
                    )
                elif decision.kind == "low_record_suspect":
                    if transition.emit_escalation_event:
                        events_to_persist = [
                            ChangeEvent(
                                event_id=self._new_id(finished_at),
                                source_id=current_source.source_id,
                                run_id=run_id,
                                record_key=None,
                                kind="incident",
                                changed_fields=[],
                                before=None,
                                after={
                                    "reason": "consecutive_suspect_escalation",
                                    "consecutive_suspect_runs": transition.next_consecutive_suspect,
                                    "detail": decision.reason,
                                },
                                quarantined=True,
                                created_at=finished_at,
                            )
                        ]
                    else:
                        events_to_persist = []
                else:
                    events_to_persist = list(decision.events)

                changes_detected = sum(1 for evt in events_to_persist if not evt.quarantined)

                if decision.apply_diff:
                    RecordRepository.upsert_many(conn, current_source.source_id, diff.next_records)
                if events_to_persist:
                    ChangeEventRepository.insert_many(conn, events_to_persist)

                updated_source = current_source.model_copy(
                    update={
                        "health_state": transition.next_state,
                        "baseline_established": (
                            True if decision.apply_diff else current_source.baseline_established
                        ),
                        "consecutive_suspect_runs": transition.next_consecutive_suspect,
                        "last_run_at": finished_at,
                        "last_healthy_at": (
                            finished_at
                            if transition.next_state == "healthy"
                            else current_source.last_healthy_at
                        ),
                        "last_healthy_bundle_id": (
                            bundle.bundle_id
                            if transition.next_state == "healthy"
                            else current_source.last_healthy_bundle_id
                        ),
                        "updated_at": max(
                            finished_at,
                            current_source.created_at,
                            current_source.updated_at,
                        ),
                    }
                )
                SourceRepository.update(conn, updated_source)

                health_metrics = HealthMetrics(
                    record_count=len(validated_records),
                    rolling_median=rolling_median,
                    key_overlap=diff.key_overlap,
                    required_fill_rate=required_fill_rate,
                    dom_fingerprint=None,
                    health_state=transition.next_state,
                    graduation_state=updated_source.graduation_state,
                )
                error_message = (
                    decision.reason
                    if decision.kind in ("key_drift", "low_record_suspect")
                    else None
                )
                final_run = RunRow(
                    run_id=run_id,
                    source_id=current_source.source_id,
                    spec_version=spec.version,
                    status=run_status,
                    started_at=started_at,
                    finished_at=finished_at,
                    duration_ms=duration_ms,
                    records_extracted=len(validated_records),
                    changes_detected=changes_detected,
                    llm_calls=0,
                    total_tokens=0,
                    health_metrics=health_metrics,
                    error_message=error_message,
                )
                RunRepository.update(conn, final_run)
                return _Stage5Commit(
                    updated_source=updated_source,
                    final_run=final_run,
                    diff=diff,
                    decision=decision,
                    transition=transition,
                    run_status=run_status,
                    changes_detected=changes_detected,
                )

            stage5 = await self._db.run(_commit_stage5)
            run_finalized = True

            # Post-commit SSE: extract.completed, diff.computed,
            # optional health.changed, and run.finished.
            self._safe_publish(
                make_extract_completed_event(
                    source.source_id,
                    run_id,
                    status="ok",
                    record_count=len(validated_records),
                    fill_rate=fill_rate,
                    radar_id=self._radar_id,
                    now=finished_at,
                )
            )
            self._safe_publish(
                make_diff_computed_event(
                    source.source_id,
                    run_id,
                    baseline=stage5.diff.is_baseline,
                    new_count=len(stage5.diff.new_keys),
                    changed_count=len(stage5.diff.changed_keys),
                    gone_count=len(stage5.diff.gone_keys),
                    bulk_summary=(stage5.decision.kind == "bulk_rotation"),
                    quarantined=not stage5.decision.apply_diff,
                    radar_id=self._radar_id,
                    now=finished_at,
                )
            )
            if stage5.transition.state_changed:
                self._safe_publish(
                    make_health_changed_event(
                        source.source_id,
                        run_id,
                        previous_state=stage5.transition.previous_state,
                        new_state=stage5.transition.next_state,
                        reason=stage5.transition.reason,
                        consecutive_suspect_runs=stage5.transition.next_consecutive_suspect,
                        radar_id=self._radar_id,
                        now=finished_at,
                    )
                )
            self._safe_publish(
                make_run_finished_event(
                    source.source_id,
                    run_id,
                    status=stage5.run_status,
                    records_extracted=len(validated_records),
                    changes_detected=stage5.changes_detected,
                    health_state=stage5.transition.next_state,
                    is_stale=stage5.transition.is_stale,
                    duration_ms=duration_ms,
                    radar_id=self._radar_id,
                    now=finished_at,
                )
            )

            # Stage 6: Best-effort post-commit snapshot pruning (never fails committed run).
            await self._best_effort_prune(
                source.source_id,
                now=finished_at,
                last_healthy_bundle_id=stage5.updated_source.last_healthy_bundle_id,
            )
            return stage5.final_run.to_run_result()

        except BaseException as exc:
            if not run_finalized:
                await self._finalize_interrupted_run(
                    source=source,
                    run_id=run_id,
                    spec_version=spec.version,
                    started_at=started_at,
                    exc=exc,
                )
            raise

    async def _finalize_interrupted_run(
        self,
        *,
        source: SourceRow,
        run_id: str,
        spec_version: int,
        started_at: datetime,
        exc: BaseException,
    ) -> None:
        finished_at = self._effective_finished_at(started_at)
        duration_ms = self._duration_ms(started_at, finished_at)
        error_message = _format_exception_message(exc)

        def _commit_interrupted(conn: sqlite3.Connection) -> SourceRow:
            interrupted_run = RunRow(
                run_id=run_id,
                source_id=source.source_id,
                spec_version=spec_version,
                status="interrupted",
                started_at=started_at,
                finished_at=finished_at,
                duration_ms=duration_ms,
                records_extracted=0,
                changes_detected=0,
                llm_calls=0,
                total_tokens=0,
                health_metrics=None,
                error_message=error_message,
            )
            RunRepository.update(conn, interrupted_run)
            current_source = SourceRepository.get(conn, source.source_id)
            return current_source if current_source is not None else source

        try:
            current_source = await self._db.run(_commit_interrupted)
        except Exception:
            logger.exception(
                "Failed to persist interrupted status for run %s (source %s)",
                run_id,
                source.source_id,
            )
            return

        # Publish strictly AFTER interrupted status is committed in SQLite.
        self._safe_publish(
            make_run_finished_event(
                source.source_id,
                run_id,
                status="interrupted",
                records_extracted=0,
                changes_detected=0,
                health_state=current_source.health_state,
                is_stale=current_source.is_stale,
                duration_ms=duration_ms,
                radar_id=self._radar_id,
                now=finished_at,
            )
        )

    async def _best_effort_prune(
        self,
        source_id: str,
        *,
        now: datetime,
        last_healthy_bundle_id: str | None,
    ) -> None:
        protected: frozenset[str] = (
            frozenset({last_healthy_bundle_id})
            if last_healthy_bundle_id is not None
            else frozenset()
        )
        try:

            def _prune_db_tx(conn: sqlite3.Connection) -> tuple[list[str], frozenset[str]]:
                pruned_ids = self._snapshot_store.prune_source_db(
                    conn,
                    source_id,
                    now=now,
                    protected_bundle_ids=protected,
                )
                remaining_ids = {
                    row.bundle_id for row in SnapshotRepository.list_for_source(conn, source_id)
                }
                current_source = SourceRepository.get(conn, source_id)
                if current_source is not None and current_source.last_healthy_bundle_id is not None:
                    remaining_ids.add(current_source.last_healthy_bundle_id)
                remaining_ids.update(protected)
                return pruned_ids, frozenset(remaining_ids)

            pruned_bundle_ids, remaining_bundle_ids = await self._db.run(_prune_db_tx)
            await asyncio.to_thread(
                self._snapshot_store.cleanup_pruned_and_orphan_files,
                source_id,
                pruned_bundle_ids,
                remaining_bundle_ids,
            )
        except Exception:
            logger.warning(
                "Best-effort snapshot prune failed for source %s",
                source_id,
                exc_info=True,
            )


__all__ = [
    "FetcherProtocol",
    "RunAlreadyInProgressError",
    "SnapshotStoreProtocol",
    "SourceNotFoundError",
    "SourceRunOrchestrator",
]
