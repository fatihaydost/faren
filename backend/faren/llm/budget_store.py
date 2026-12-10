"""Unified async TokenBudgetStore protocol with in-memory and SQLite ledger implementations."""

from __future__ import annotations

import asyncio
import sqlite3
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, Protocol, runtime_checkable

from faren.llm.guards import TokenBudgetTracker
from faren.llm.models import BudgetExceededError
from faren.storage.db import Database
from faren.time import format_sqlite_utc, validate_utc_datetime

BudgetScope = Literal["source", "global"]
BudgetLedgerState = Literal["reserved", "settled", "expired", "released"]

GLOBAL_BUDGET_KEY: str = "global"
DEFAULT_PRUNE_OLDER_THAN_DAYS: int = 30


def _require_non_blank(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    return value


def _require_int_not_bool(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an int (bool is not allowed)")
    return value


def _require_non_negative_int(value: Any, field_name: str) -> int:
    parsed = _require_int_not_bool(value, field_name)
    if parsed < 0:
        raise ValueError(f"{field_name} must be >= 0")
    return parsed


def _validate_scope(scope: str) -> BudgetScope:
    if scope == "source":
        return "source"
    if scope == "global":
        return "global"
    raise ValueError(f"scope must be 'source' or 'global', got {scope!r}")


def _validate_day_utc_str(value: str, field_name: str = "day_utc") -> str:
    _require_non_blank(value, field_name)
    if len(value) != 10 or date.fromisoformat(value).isoformat() != value:
        raise ValueError(f"{field_name} must be an ISO YYYY-MM-DD date string, got {value!r}")
    return value


@runtime_checkable
class TokenBudgetStore(Protocol):
    """Unified async reserve-then-settle token budget boundary for ``LLMRouter`` (B-R2)."""

    async def reserve(
        self,
        budget_key: str,
        estimated_tokens: int,
        *,
        source_daily_limit: int | None,
        global_daily_limit: int | None,
    ) -> str:
        """Atomically reserve ``estimated_tokens`` against active source and/or global caps."""
        ...

    async def settle(self, reservation_id: str, actual_tokens: int) -> int:
        """Finalize ``reservation_id`` to ``max(0, actual_tokens)`` on its original UTC day."""
        ...

    async def release(self, reservation_id: str) -> int:
        """Release ``reservation_id`` strictly for pre-network failures (zero quota charged)."""
        ...

    async def daily_total(
        self,
        scope: BudgetScope,
        budget_key: str,
        *,
        day_utc: str | None = None,
    ) -> int:
        """Return UTC daily usage (``reserved + settled + expired``, excluding ``released``)."""
        ...


class InMemoryTokenBudgetStore:
    """Async ``TokenBudgetStore`` adapter wrapping an in-memory ``TokenBudgetTracker`` (B-R2)."""

    def __init__(
        self,
        tracker: TokenBudgetTracker | None = None,
        *,
        today_utc_fn: Callable[[], date | datetime | str] | None = None,
    ) -> None:
        if tracker is not None and today_utc_fn is not None:
            raise ValueError(
                "Cannot pass both tracker and today_utc_fn to InMemoryTokenBudgetStore"
            )
        self._tracker: TokenBudgetTracker = (
            tracker if tracker is not None else TokenBudgetTracker(today_fn=today_utc_fn)
        )

    @property
    def tracker(self) -> TokenBudgetTracker:
        """Return the underlying synchronous ``TokenBudgetTracker``."""
        return self._tracker

    async def reserve(
        self,
        budget_key: str,
        estimated_tokens: int,
        *,
        source_daily_limit: int | None,
        global_daily_limit: int | None,
    ) -> str:
        """Atomically reserve tokens against per-source and/or global daily limits in memory."""
        return self._tracker.reserve_scoped(
            budget_key,
            estimated_tokens,
            source_daily_limit=source_daily_limit,
            global_daily_limit=global_daily_limit,
            global_key=GLOBAL_BUDGET_KEY,
        )

    async def settle(self, reservation_id: str, actual_tokens: int) -> int:
        """Finalize ``reservation_id`` to ``max(0, actual_tokens)`` on its reservation UTC day."""
        return self._tracker.settle(reservation_id, actual_tokens)

    async def release(self, reservation_id: str) -> int:
        """Release a pre-network reservation without charging daily quota."""
        return self._tracker.release(reservation_id)

    async def daily_total(
        self,
        scope: BudgetScope,
        budget_key: str = GLOBAL_BUDGET_KEY,
        *,
        day_utc: str | None = None,
    ) -> int:
        """Return active reserved + settled tokens for ``(scope, budget_key, day_utc)``."""
        valid_scope = _validate_scope(scope)
        return self._tracker.daily_total(valid_scope, budget_key, day_utc=day_utc)


class SqliteTokenBudgetStore:
    """Persistent atomic SQLite ``llm_budget_ledger`` store with conservative crash expiry."""

    def __init__(
        self,
        db: Database,
        *,
        today_utc_fn: Callable[[], date | datetime | str] | None = None,
        now_utc_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._db: Database = db
        self._today_utc_fn: Callable[[], date | datetime | str] | None = today_utc_fn
        self._now_utc_fn: Callable[[], datetime] = now_utc_fn or (lambda: datetime.now(UTC))

    @property
    def db(self) -> Database:
        """Return the backing ``Database`` handle."""
        return self._db

    def _current_now_utc(self) -> datetime:
        return validate_utc_datetime(self._now_utc_fn())

    def _resolve_day_utc(self, now_utc: datetime) -> str:
        if self._today_utc_fn is None:
            return now_utc.date().isoformat()
        raw = self._today_utc_fn()
        if isinstance(raw, datetime):
            return validate_utc_datetime(raw).date().isoformat()
        if isinstance(raw, date):
            return raw.isoformat()
        if isinstance(raw, str):
            return _validate_day_utc_str(raw, "today_utc_fn")
        raise ValueError(
            "today_utc_fn must return a timezone-aware datetime, date, or YYYY-MM-DD str"
        )

    @staticmethod
    def _query_used_and_reserved(
        conn: sqlite3.Connection,
        *,
        day_utc: str,
        scope: BudgetScope,
        budget_key: str,
    ) -> tuple[int, int]:
        row = conn.execute(
            """
            SELECT
                COALESCE(
                    SUM(
                        CASE
                            WHEN state IN ('settled', 'expired') THEN settled_tokens
                            ELSE 0
                        END
                    ),
                    0
                ) AS used_tokens,
                COALESCE(
                    SUM(
                        CASE
                            WHEN state = 'reserved' THEN reserved_tokens
                            ELSE 0
                        END
                    ),
                    0
                ) AS reserved_tokens
            FROM llm_budget_ledger
            WHERE day_utc = ?
              AND scope = ?
              AND budget_key = ?
              AND state IN ('reserved', 'settled', 'expired')
            """,
            (day_utc, scope, budget_key),
        ).fetchone()
        if row is None:
            return (0, 0)
        return (int(row["used_tokens"]), int(row["reserved_tokens"]))

    async def reserve(
        self,
        budget_key: str,
        estimated_tokens: int,
        *,
        source_daily_limit: int | None,
        global_daily_limit: int | None,
    ) -> str:
        """Atomically check and reserve tokens in one ``Database.run`` transaction (R7a, Fable #3).

        Counts ``reserved + settled + expired`` and strictly excludes ``released``. Raises
        ``BudgetExceededError`` with zero rows written if either active cap would be exceeded.
        """
        _require_non_blank(budget_key, "budget_key")
        est = _require_non_negative_int(estimated_tokens, "estimated_tokens")

        src_limit: int | None = (
            _require_non_negative_int(source_daily_limit, "source_daily_limit")
            if source_daily_limit is not None
            else None
        )
        glb_limit: int | None = (
            _require_non_negative_int(global_daily_limit, "global_daily_limit")
            if global_daily_limit is not None
            else None
        )
        if src_limit is None and glb_limit is None:
            raise ValueError(
                "At least one of source_daily_limit or global_daily_limit must be provided"
            )

        reservation_id = f"res_{uuid.uuid4().hex}"

        def _reserve(conn: sqlite3.Connection) -> str:
            now_utc = self._current_now_utc()
            created_at = format_sqlite_utc(now_utc)
            day_utc = self._resolve_day_utc(now_utc)

            if src_limit is not None:
                used_src, reserved_src = self._query_used_and_reserved(
                    conn,
                    day_utc=day_utc,
                    scope="source",
                    budget_key=budget_key,
                )
                if (
                    used_src + reserved_src >= src_limit
                    or used_src + reserved_src + est > src_limit
                ):
                    raise BudgetExceededError(
                        budget_key,
                        used=used_src,
                        reserved=reserved_src,
                        requested=est,
                        daily_limit=src_limit,
                    )

            if glb_limit is not None:
                used_glb, reserved_glb = self._query_used_and_reserved(
                    conn,
                    day_utc=day_utc,
                    scope="global",
                    budget_key=GLOBAL_BUDGET_KEY,
                )
                if (
                    used_glb + reserved_glb >= glb_limit
                    or used_glb + reserved_glb + est > glb_limit
                ):
                    raise BudgetExceededError(
                        GLOBAL_BUDGET_KEY,
                        used=used_glb,
                        reserved=reserved_glb,
                        requested=est,
                        daily_limit=glb_limit,
                    )

            if src_limit is not None:
                conn.execute(
                    """
                    INSERT INTO llm_budget_ledger (
                        reservation_id, scope, budget_key, reserved_tokens, settled_tokens,
                        state, day_utc, created_at, settled_at
                    ) VALUES (?, 'source', ?, ?, 0, 'reserved', ?, ?, NULL)
                    """,
                    (reservation_id, budget_key, est, day_utc, created_at),
                )
            if glb_limit is not None:
                conn.execute(
                    """
                    INSERT INTO llm_budget_ledger (
                        reservation_id, scope, budget_key, reserved_tokens, settled_tokens,
                        state, day_utc, created_at, settled_at
                    ) VALUES (?, 'global', ?, ?, 0, 'reserved', ?, ?, NULL)
                    """,
                    (reservation_id, GLOBAL_BUDGET_KEY, est, day_utc, created_at),
                )
            return reservation_id

        try:
            return await self._db.run(_reserve)
        except asyncio.CancelledError:
            # If the worker thread already started or committed _reserve before cancellation,
            # queue a shielded release on the single-writer executor so no row stays 'reserved'.
            await asyncio.shield(self.release(reservation_id))
            raise

    async def settle(self, reservation_id: str, actual_tokens: int) -> int:
        """Transition ``reserved -> settled`` preserving the reservation's original ``day_utc``.

        Idempotent: returns ``max(0, actual_tokens)`` on transition, or ``0`` if already terminal
        or unknown.
        """
        _require_non_blank(reservation_id, "reservation_id")
        actual = _require_int_not_bool(actual_tokens, "actual_tokens")
        applied = max(0, actual)

        def _settle(conn: sqlite3.Connection) -> int:
            settled_at = format_sqlite_utc(self._current_now_utc())
            cursor = conn.execute(
                """
                UPDATE llm_budget_ledger
                SET state = 'settled',
                    settled_tokens = ?,
                    settled_at = ?
                WHERE reservation_id = ?
                  AND state = 'reserved'
                """,
                (applied, settled_at, reservation_id),
            )
            return applied if cursor.rowcount > 0 else 0

        return await self._db.run(_settle)

    async def release(self, reservation_id: str) -> int:
        """Transition ``reserved -> released`` (``settled_tokens = 0``) for pre-network failures.

        Idempotent: returns released token count on transition, or ``0`` if already terminal
        or unknown.
        """
        _require_non_blank(reservation_id, "reservation_id")

        def _release(conn: sqlite3.Connection) -> int:
            row = conn.execute(
                """
                SELECT reserved_tokens
                FROM llm_budget_ledger
                WHERE reservation_id = ?
                  AND state = 'reserved'
                LIMIT 1
                """,
                (reservation_id,),
            ).fetchone()
            if row is None:
                return 0
            released_tokens = int(row["reserved_tokens"])
            settled_at = format_sqlite_utc(self._current_now_utc())
            conn.execute(
                """
                UPDATE llm_budget_ledger
                SET state = 'released',
                    settled_tokens = 0,
                    settled_at = ?
                WHERE reservation_id = ?
                  AND state = 'reserved'
                """,
                (settled_at, reservation_id),
            )
            return released_tokens

        return await self._db.run(_release)

    async def daily_total(
        self,
        scope: BudgetScope,
        budget_key: str = GLOBAL_BUDGET_KEY,
        *,
        day_utc: str | None = None,
    ) -> int:
        """Return UTC daily total of ``reserved + settled + expired`` (excluding ``released``)."""
        valid_scope = _validate_scope(scope)
        _require_non_blank(budget_key, "budget_key")
        explicit_day = _validate_day_utc_str(day_utc, "day_utc") if day_utc is not None else None

        def _daily_total(conn: sqlite3.Connection) -> int:
            target_day = (
                explicit_day
                if explicit_day is not None
                else self._resolve_day_utc(self._current_now_utc())
            )
            row = conn.execute(
                """
                SELECT COALESCE(
                    SUM(
                        CASE
                            WHEN state = 'reserved' THEN reserved_tokens
                            WHEN state IN ('settled', 'expired') THEN settled_tokens
                            ELSE 0
                        END
                    ),
                    0
                ) AS total_tokens
                FROM llm_budget_ledger
                WHERE day_utc = ?
                  AND scope = ?
                  AND budget_key = ?
                  AND state IN ('reserved', 'settled', 'expired')
                """,
                (target_day, valid_scope, budget_key),
            ).fetchone()
            return int(row["total_tokens"]) if row is not None else 0

        return await self._db.run(_daily_total)

    async def expire_stale_reservations(
        self,
        *,
        now: datetime | None = None,
        prune_older_than_days: int = DEFAULT_PRUNE_OLDER_THAN_DAYS,
    ) -> tuple[int, int]:
        """Startup crash sweep: expire stranded ``reserved`` rows and prune old terminal rows (b4).

        Transitions all ``state = 'reserved'`` rows to ``state = 'expired'`` with
        ``settled_tokens = reserved_tokens`` (conservative accounting per R7a), then deletes
        terminal rows (``settled``/``expired``/``released``) with ``day_utc < cutoff_day_utc``.
        Returns ``(expired_count, pruned_count)``.
        """
        prune_days = _require_non_negative_int(prune_older_than_days, "prune_older_than_days")
        explicit_now = validate_utc_datetime(now) if now is not None else None

        def _sweep(conn: sqlite3.Connection) -> tuple[int, int]:
            resolved_now = explicit_now if explicit_now is not None else self._current_now_utc()
            settled_at = format_sqlite_utc(resolved_now)
            reference_day = (
                resolved_now.date()
                if explicit_now is not None
                else date.fromisoformat(self._resolve_day_utc(resolved_now))
            )
            cutoff_day_utc = (reference_day - timedelta(days=prune_days)).isoformat()

            expire_cursor = conn.execute(
                """
                UPDATE llm_budget_ledger
                SET state = 'expired',
                    settled_tokens = reserved_tokens,
                    settled_at = ?
                WHERE state = 'reserved'
                """,
                (settled_at,),
            )
            expired_count = expire_cursor.rowcount

            prune_cursor = conn.execute(
                """
                DELETE FROM llm_budget_ledger
                WHERE day_utc < ?
                  AND state IN ('settled', 'expired', 'released')
                """,
                (cutoff_day_utc,),
            )
            pruned_count = prune_cursor.rowcount
            return (expired_count, pruned_count)

        return await self._db.run(_sweep)


__all__ = [
    "DEFAULT_PRUNE_OLDER_THAN_DAYS",
    "GLOBAL_BUDGET_KEY",
    "BudgetLedgerState",
    "BudgetScope",
    "InMemoryTokenBudgetStore",
    "SqliteTokenBudgetStore",
    "TokenBudgetStore",
]
