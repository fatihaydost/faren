"""Claim-before-run ``asyncio`` background scheduler for Radar sources (C1, C10).

Ownership contract (C1.6): the scheduler only *claims* a due source by advancing
``next_run_at`` before launching it; the orchestrator owns completion bookkeeping.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import math
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING

# Bound as a module (not names) so ``faren.radar`` can re-export ``RadarScheduler`` while
# ``faren.storage.repositories`` is still initializing (it imports ``faren.radar.models``).
from faren.radar.models import ScheduledRunExecutor, compute_next_run_at
from faren.storage import repositories as _repositories
from faren.time import validate_utc_datetime

if TYPE_CHECKING:
    from faren.storage.db import Database
    from faren.storage.repositories import SourceRow

logger = logging.getLogger(__name__)

_MIN_DUE_QUERY_LIMIT: int = 20
_DUE_QUERY_LIMIT_FACTOR: int = 4


def _default_now() -> datetime:
    return datetime.now(UTC)


@functools.cache
def _clean_skip_exception_types() -> tuple[type[BaseException], ...]:
    """Resolve exceptions that represent clean scheduling skips (C1.3, C6).

    Imported lazily so ``faren.radar`` never pulls in the orchestrator at import time.
    """
    from faren.sources.orchestrator import (
        RunAlreadyInProgressError,
        SourceNotFoundError,
        SourceRepairInProgressError,
    )
    from faren.sources.probation import SourceNotReadyError

    return (
        RunAlreadyInProgressError,
        SourceNotReadyError,
        SourceNotFoundError,
        SourceRepairInProgressError,
    )


def _validate_positive_finite(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number > 0, got {value!r}")
    as_float = float(value)
    if not math.isfinite(as_float) or as_float <= 0.0:
        raise ValueError(f"{name} must be a finite number > 0, got {value!r}")
    return as_float


class RadarScheduler:
    """Periodically launches due scheduled sources through a ``ScheduledRunExecutor``."""

    def __init__(
        self,
        *,
        db: Database,
        executor: ScheduledRunExecutor,
        concurrency_semaphore: asyncio.Semaphore | None = None,
        tick_interval_s: float = 5.0,
        max_concurrent_runs: int = 2,
        now_fn: Callable[[], datetime] = _default_now,
        jitter_fn: Callable[[], float] | None = None,
    ) -> None:
        self._tick_interval_s = _validate_positive_finite(tick_interval_s, "tick_interval_s")
        if (
            isinstance(max_concurrent_runs, bool)
            or not isinstance(max_concurrent_runs, int)
            or max_concurrent_runs < 1
        ):
            raise ValueError(
                f"max_concurrent_runs must be an int >= 1, got {max_concurrent_runs!r}"
            )
        self._db = db
        self._executor = executor
        self._max_concurrent_runs = max_concurrent_runs
        self._concurrency_semaphore = (
            concurrency_semaphore
            if concurrency_semaphore is not None
            else asyncio.Semaphore(max_concurrent_runs)
        )
        self._now_fn = now_fn
        self._jitter_fn = jitter_fn
        self._in_flight: set[str] = set()
        self._run_tasks: dict[asyncio.Task[None], str] = {}
        self._background_errors: list[BaseException] = []
        self._loop_task: asyncio.Task[None] | None = None
        self._tick_lock = asyncio.Lock()
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def in_flight(self) -> frozenset[str]:
        return frozenset(self._in_flight)

    def start(self) -> None:
        """Spawn the background tick loop once; no-op if already running or closed."""
        if self._closed:
            return
        if self._loop_task is not None and not self._loop_task.done():
            return
        self._loop_task = asyncio.create_task(self._tick_loop(), name="faren-radar-scheduler")

    async def _tick_loop(self) -> None:
        while not self._closed:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except AssertionError:
                raise
            except Exception:
                logger.exception("Radar scheduler tick failed; retrying on next tick")
            await asyncio.sleep(self._tick_interval_s)

    async def run_once(self) -> list[str]:
        """Run one deterministic scheduler tick and return the launched ``source_id`` list."""
        if self._closed:
            return []
        async with self._tick_lock:
            return await self._tick()

    async def _tick(self) -> list[str]:
        now = validate_utc_datetime(self._now_fn())
        limit = max(_MIN_DUE_QUERY_LIMIT, self._max_concurrent_runs * _DUE_QUERY_LIMIT_FACTOR)
        repo = _repositories.SourceRepository
        due = await self._db.run(
            lambda conn: repo.list_due_for_schedule(conn, now=now, limit=limit)
        )
        launched: list[str] = []
        semaphore = self._concurrency_semaphore
        for row in due:
            if (
                self._closed
                or self._max_concurrent_runs - len(self._in_flight) <= 0
                or semaphore.locked()
            ):
                # No local slot or no shared permit: stop before claiming anything else, so
                # unclaimed sources keep their next_run_at and are picked up on a later tick.
                break
            source_id = row.source_id
            if source_id in self._in_flight or self._executor.get_source_lock(source_id).locked():
                # C1.3: a run is already active; leave next_run_at untouched.
                logger.debug("Skipping scheduled source %s: run already in progress", source_id)
                continue
            # A permit is available (checked above with no await in between), so this
            # acquire completes immediately. The permit is held across the claim and then
            # handed to the run task; any other exit releases it right away.
            await semaphore.acquire()
            permit_handed_off = False
            try:
                if not await self._claim(row, now):
                    logger.debug(
                        "Skipping scheduled source %s: claim lost to concurrent change", source_id
                    )
                    continue
                if self._closed:
                    break
                self._spawn_run(source_id)
                permit_handed_off = True
            finally:
                if not permit_handed_off:
                    semaphore.release()
            launched.append(source_id)
        return launched

    async def _claim(self, row: SourceRow, now: datetime) -> bool:
        """Advance ``next_run_at`` BEFORE launching the run (C1.1, C1.5)."""
        # Passed through unchanged so compute_next_run_at rejects bool/non-finite/negative.
        jitter_s = self._jitter_fn() if self._jitter_fn is not None else 0.0
        claimed_next = compute_next_run_at(
            now,
            interval_s=row.schedule_interval_s,
            consecutive_fetch_errors=0,
            jitter_s=jitter_s,
        )
        source_id = row.source_id

        def _do(conn: sqlite3.Connection) -> bool:
            return _repositories.SourceRepository.claim_scheduled_run(
                conn, source_id, next_run_at=claimed_next, updated_at=now
            )

        return await self._db.run(_do)

    def _spawn_run(self, source_id: str) -> None:
        """Launch the run task; it takes ownership of the already-acquired semaphore permit."""
        self._in_flight.add(source_id)
        task = asyncio.create_task(
            self._run_scheduled(source_id), name=f"faren-radar-scheduled-run:{source_id}"
        )
        self._run_tasks[task] = source_id
        task.add_done_callback(self._on_run_done)

    def _on_run_done(self, task: asyncio.Task[None]) -> None:
        # Single cleanup owner: runs even when the task is cancelled before its coroutine
        # ever started, so the permit and the in-flight marker are always released once.
        source_id = self._run_tasks.pop(task, None)
        if source_id is not None:
            self._in_flight.discard(source_id)
            self._concurrency_semaphore.release()
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            self._background_errors.append(exc)

    async def _run_scheduled(self, source_id: str) -> None:
        try:
            if self._closed:
                return
            result = await self._executor.run_source(source_id, trigger="scheduled")
            logger.debug(
                "Scheduled run for source %s finished with status %s", source_id, result.status
            )
        except asyncio.CancelledError:
            raise
        except AssertionError:
            raise
        except _clean_skip_exception_types() as exc:
            logger.debug("Scheduled run for source %s skipped cleanly: %s", source_id, exc)
        except Exception:
            logger.exception("Scheduled run for source %s failed unexpectedly", source_id)

    async def wait_active_runs(self) -> None:
        """Await every tracked scheduled run task and propagate ``AssertionError`` (C6)."""
        collected: list[BaseException] = []
        seen_ids: set[int] = set()

        def _record_error(exc: BaseException) -> None:
            if isinstance(exc, asyncio.CancelledError):
                return
            exc_id = id(exc)
            if exc_id not in seen_ids:
                seen_ids.add(exc_id)
                collected.append(exc)

        while self._run_tasks:
            tasks = list(self._run_tasks)
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for item in results:
                if isinstance(item, BaseException):
                    _record_error(item)

        await asyncio.sleep(0)
        while self._background_errors:
            _record_error(self._background_errors.pop(0))

        for err in collected:
            if isinstance(err, AssertionError):
                raise err

    async def close(self, timeout_s: float = 5.0) -> None:
        """Stop the tick loop and cancel/await active scheduled runs within ``timeout_s``."""
        timeout = _validate_positive_finite(timeout_s, "timeout_s")
        self._closed = True
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout

        collected: list[BaseException] = []
        seen_ids: set[int] = set()

        def _record_error(exc: BaseException) -> None:
            if isinstance(exc, asyncio.CancelledError):
                return
            exc_id = id(exc)
            if exc_id not in seen_ids:
                seen_ids.add(exc_id)
                collected.append(exc)

        def _remaining() -> float:
            return max(0.0, deadline - loop.time())

        loop_task = self._loop_task
        self._loop_task = None
        if loop_task is not None:
            if not loop_task.done():
                loop_task.cancel()
                # asyncio.wait never raises the task's own CancelledError; only an external
                # cancellation of close() itself propagates from here.
                _, loop_pending = await asyncio.wait({loop_task}, timeout=_remaining())
                if loop_pending:
                    logger.warning("Radar scheduler close timed out waiting for the tick loop")
            if loop_task.done() and not loop_task.cancelled():
                loop_exc = loop_task.exception()
                if loop_exc is not None:
                    _record_error(loop_exc)

        tasks = list(self._run_tasks)
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=_remaining())
            for task in done:
                try:
                    task.result()
                except asyncio.CancelledError:
                    pass
                except BaseException as exc:
                    _record_error(exc)
            if pending:
                logger.warning(
                    "Radar scheduler close timed out with %d run task(s) still pending",
                    len(pending),
                )

        # Let queued done callbacks run so _background_errors is drained cleanly.
        await asyncio.sleep(0)
        while self._background_errors:
            _record_error(self._background_errors.pop(0))

        for err in collected:
            if isinstance(err, AssertionError):
                raise err
