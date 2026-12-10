"""Tests for migration 0003_llm_budget.sql, unified TokenBudgetStore, and router settlement."""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict

from faren.api.app import create_app
from faren.llm.budget_store import (
    GLOBAL_BUDGET_KEY,
    InMemoryTokenBudgetStore,
    SqliteTokenBudgetStore,
    TokenBudgetStore,
)
from faren.llm.fake import FakeInvocation, FakeLLM, FakeScriptedStep
from faren.llm.guards import TokenBudgetTracker, estimate_messages_tokens
from faren.llm.models import (
    BudgetExceededError,
    LLMChainExhaustedError,
    ModelTarget,
    RouterConfig,
)
from faren.llm.router import LLMRouter, RawLLMOutcome
from faren.records.models import FieldDef, RecordSchema
from faren.sources.models import (
    BuiltinExtractorRef,
    FetchPlan,
    SourceSpec,
)
from faren.storage.db import DEFAULT_MIGRATIONS_DIR, Database
from faren.storage.repositories import SourceSpecRepository
from faren.time import format_sqlite_utc


class _BudgetSampleOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    count: int


def _make_target(name: str, *, timeout_s: float = 30.0, max_tokens: int = 512) -> ModelTarget:
    return ModelTarget(
        name=name,
        provider="fake",
        model=f"fake/{name}",
        timeout_s=timeout_s,
        max_tokens=max_tokens,
    )


async def test_migration_0003_is_idempotent_and_preserves_existing_0002_rows(
    tmp_path: Path,
) -> None:
    """0003_llm_budget.sql upgrades an existing 0002 DB idempotently and respects b3."""
    db_path = tmp_path / "upgrade_0003.db"
    pre_0003_dir = tmp_path / "migrations_pre_0003"
    pre_0003_dir.mkdir()
    shutil.copy2(DEFAULT_MIGRATIONS_DIR / "0001_initial.sql", pre_0003_dir / "0001_initial.sql")
    shutil.copy2(
        DEFAULT_MIGRATIONS_DIR / "0002_core_tables.sql",
        pre_0003_dir / "0002_core_tables.sql",
    )
    up_to_0003_dir = tmp_path / "migrations_0001_0003"
    up_to_0003_dir.mkdir()
    for mig_name in ("0001_initial.sql", "0002_core_tables.sql", "0003_llm_budget.sql"):
        shutil.copy2(DEFAULT_MIGRATIONS_DIR / mig_name, up_to_0003_dir / mig_name)

    db = Database(db_path)
    try:
        applied_initial = await db.initialize(migrations_dir=pre_0003_dir)
        assert applied_initial == ["0001_initial.sql", "0002_core_tables.sql"]
        assert await db.schema_version() == "0002_core_tables.sql"

        seeded_at = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
        seeded_at_str = format_sqlite_utc(seeded_at)
        seeded_spec = SourceSpec(
            version=1,
            fetch_plan=FetchPlan(seed_urls=["https://example.org/grants"]),
            record_schema=RecordSchema(fields=[FieldDef(name="id", type="str", required=True)]),
            record_key=["id"],
            extractor=BuiltinExtractorRef(builtin_id="fixture_announcements_v1"),
        )

        def _seed_0002_rows(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO sources (
                    source_id, name, active_spec_version, graduation_state, health_state,
                    baseline_established, consecutive_suspect_runs, created_at, updated_at
                ) VALUES (?, ?, 1, 'exploring', 'healthy', 0, 0, ?, ?)
                """,
                ("src_existing", "Pre-0003 Source", seeded_at_str, seeded_at_str),
            )
            SourceSpecRepository.insert(conn, "src_existing", seeded_spec, created_at=seeded_at)

        await db.run(_seed_0002_rows)

        # Upgrade using pinned 0001..0003 migrations dir containing 0003_llm_budget.sql.
        applied_upgrade = await db.initialize(migrations_dir=up_to_0003_dir)
        assert applied_upgrade == ["0003_llm_budget.sql"]
        assert await db.schema_version() == "0003_llm_budget.sql"
        # Re-running migrations is strictly idempotent.
        assert await db.initialize(migrations_dir=up_to_0003_dir) == []

        def _verify_schema_and_preserved_rows(conn: sqlite3.Connection) -> None:
            # Existing 0002 rows are completely intact.
            loaded_source = conn.execute(
                "SELECT source_id, name FROM sources WHERE source_id = ?",
                ("src_existing",),
            ).fetchone()
            assert loaded_source is not None
            assert str(loaded_source["name"]) == "Pre-0003 Source"
            loaded_spec = SourceSpecRepository.get(conn, "src_existing", 1)
            assert loaded_spec is not None
            assert loaded_spec.record_key == ["id"]

            # Both new tables and the ledger index exist.
            tables = {
                str(row["name"])
                for row in conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
            assert {"llm_budget_ledger", "model_configs"}.issubset(tables)

            ledger_indexes = [
                str(row["name"])
                for row in conn.execute("PRAGMA index_list('llm_budget_ledger')").fetchall()
            ]
            indexed_col_tuples: set[tuple[str, ...]] = set()
            for idx_name in ledger_indexes:
                cols = tuple(
                    str(r["name"])
                    for r in conn.execute(f"PRAGMA index_info('{idx_name}')").fetchall()
                )
                indexed_col_tuples.add(cols)
            assert ("day_utc", "scope", "budget_key", "state") in indexed_col_tuples

            # llm_budget_ledger CHECK constraints reject invalid scope/state/negative tokens.
            now_s = format_sqlite_utc(seeded_at)
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO llm_budget_ledger (
                        reservation_id, scope, budget_key, reserved_tokens,
                        settled_tokens, state, day_utc, created_at, settled_at
                    ) VALUES (
                        'r_bad_scope', 'invalid', 'k', 10, 0, 'reserved', '2026-12-09', ?, NULL
                    )
                    """,
                    (now_s,),
                )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO llm_budget_ledger (
                        reservation_id, scope, budget_key, reserved_tokens,
                        settled_tokens, state, day_utc, created_at, settled_at
                    ) VALUES ('r_bad_state', 'source', 'k', 10, 0, 'bogus', '2026-12-09', ?, NULL)
                    """,
                    (now_s,),
                )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO llm_budget_ledger (
                        reservation_id, scope, budget_key, reserved_tokens,
                        settled_tokens, state, day_utc, created_at, settled_at
                    ) VALUES ('r_neg', 'source', 'k', -1, 0, 'reserved', '2026-12-09', ?, NULL)
                    """,
                    (now_s,),
                )

            # b3: model_configs intentionally has NO SQLite CHECK on evolving role/provider/
            # response_format_mode enums (validated by Pydantic), while enforcing numeric bounds.
            conn.execute(
                """
                INSERT INTO model_configs (
                    role, priority, target_name, provider, model, base_url,
                    extra_body_json, supports_structured_output, response_format_mode,
                    timeout_s, max_tokens, enabled, updated_at
                ) VALUES (
                    'future_role_v2', 0, 'future-target', 'anthropic_native',
                    'claude-future', NULL, '{}', 1, 'tool_call_v2', 30.0, 4096, 1, ?
                )
                """,
                (now_s,),
            )
            mc_row = conn.execute(
                "SELECT role, provider, response_format_mode FROM model_configs "
                "WHERE role = 'future_role_v2' AND target_name = 'future-target'"
            ).fetchone()
            assert mc_row is not None
            assert str(mc_row["role"]) == "future_role_v2"
            assert str(mc_row["provider"]) == "anthropic_native"
            assert str(mc_row["response_format_mode"]) == "tool_call_v2"

            # Numeric/boolean CHECK constraints on model_configs ARE enforced.
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO model_configs (
                        role, priority, target_name, provider, model, max_tokens, updated_at
                    ) VALUES ('explorer', 0, 'bad-max-tokens', 'openrouter', 'm:free', 63, ?)
                    """,
                    (now_s,),
                )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO model_configs (
                        role, priority, target_name, provider, model, timeout_s, updated_at
                    ) VALUES ('explorer', 0, 'bad-timeout', 'openrouter', 'm:free', 0.0, ?)
                    """,
                    (now_s,),
                )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO model_configs (
                        role, priority, target_name, provider, model, updated_at
                    ) VALUES ('explorer', -1, 'bad-priority', 'openrouter', 'm:free', ?)
                    """,
                    (now_s,),
                )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO model_configs (
                        role, priority, target_name, provider, model, enabled, updated_at
                    ) VALUES ('explorer', 0, 'bad-enabled', 'openrouter', 'm:free', 2, ?)
                    """,
                    (now_s,),
                )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    """
                    INSERT INTO model_configs (
                        role, priority, target_name, provider, model,
                        supports_structured_output, updated_at
                    ) VALUES ('explorer', 0, 'bad-so', 'openrouter', 'm:free', 2, ?)
                    """,
                    (now_s,),
                )

        await db.run(_verify_schema_and_preserved_rows)
    finally:
        await db.close()


async def test_sqlite_budget_store_20_concurrent_reservations_never_exceed_source_or_global_cap(
    tmp_path: Path,
) -> None:
    """20 concurrent reservations of 1000 against limit=5500 -> exact 5 succeed, 15 fail."""
    db = Database(tmp_path / "race.db")
    try:
        await db.initialize()
        fixed_now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
        store = SqliteTokenBudgetStore(db, now_utc_fn=lambda: fixed_now)
        assert isinstance(store, TokenBudgetStore)

        # Part 1: Per-source race on single budget_key.
        async def _reserve_source() -> str:
            return await store.reserve(
                "source:race_src",
                1000,
                source_daily_limit=5500,
                global_daily_limit=None,
            )

        src_results = await asyncio.gather(
            *(_reserve_source() for _ in range(20)),
            return_exceptions=True,
        )
        src_ok = [r for r in src_results if isinstance(r, str)]
        src_err = [r for r in src_results if isinstance(r, BudgetExceededError)]
        assert len(src_ok) == 5
        assert len(src_err) == 15
        assert len(set(src_ok)) == 5
        assert await store.daily_total("source", "source:race_src") == 5000

        # Part 2: Global cap race across 20 distinct sources (source cap high, global cap=5500).
        async def _reserve_global(idx: int) -> str:
            return await store.reserve(
                f"source:distinct_{idx}",
                1000,
                source_daily_limit=10_000,
                global_daily_limit=5500,
            )

        glb_results = await asyncio.gather(
            *(_reserve_global(i) for i in range(20)),
            return_exceptions=True,
        )
        glb_ok = [r for r in glb_results if isinstance(r, str)]
        glb_err = [r for r in glb_results if isinstance(r, BudgetExceededError)]
        assert len(glb_ok) == 5
        assert len(glb_err) == 15
        assert all(err.budget_key == GLOBAL_BUDGET_KEY for err in glb_err)
        assert await store.daily_total("global", GLOBAL_BUDGET_KEY) == 5000

        # Verify atomic zero-orphan guarantee: rejected global reservations wrote ZERO source rows.
        def _count_distinct_rows(conn: sqlite3.Connection) -> tuple[int, int]:
            src_cnt_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM llm_budget_ledger "
                "WHERE scope = 'source' AND budget_key LIKE 'source:distinct_%'"
            ).fetchone()
            glb_cnt_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM llm_budget_ledger WHERE scope = 'global'"
            ).fetchone()
            assert src_cnt_row is not None and glb_cnt_row is not None
            return int(src_cnt_row["cnt"]), int(glb_cnt_row["cnt"])

        distinct_src_rows, glb_rows = await db.run(_count_distinct_rows)
        assert distinct_src_rows == 5
        assert glb_rows == 5
    finally:
        await db.close()


async def test_sqlite_budget_store_daily_total_counts_reserved_settled_expired_and_excludes_released(  # noqa: E501
    tmp_path: Path,
) -> None:
    """Pins Fable Note #3: daily_total = reserved + settled + expired, EXCLUDING released."""
    db = Database(tmp_path / "fable_note_3.db")
    try:
        await db.initialize()
        fixed_now = datetime(2026, 12, 10, 14, 0, 0, tzinfo=UTC)
        store = SqliteTokenBudgetStore(db, now_utc_fn=lambda: fixed_now)

        # 1. Create a reservation that crashes -> becomes 'expired' (300 tokens).
        res_to_expire = await store.reserve(
            "source:s1",
            300,
            source_daily_limit=1000,
            global_daily_limit=1000,
        )
        expired_cnt, pruned_cnt = await store.expire_stale_reservations(now=fixed_now)
        assert expired_cnt == 2  # source + global rows
        assert pruned_cnt == 0
        # Re-settling or re-releasing an expired reservation is an idempotent no-op.
        assert await store.settle(res_to_expire, 50) == 0
        assert await store.release(res_to_expire) == 0

        # 2. Create a reservation that settles to 250 tokens ('settled').
        res_settled = await store.reserve(
            "source:s1",
            500,
            source_daily_limit=1000,
            global_daily_limit=1000,
        )
        assert await store.settle(res_settled, 250) == 250
        assert await store.settle(res_settled, 250) == 0  # idempotent
        assert await store.release(res_settled) == 0

        # 3. Create a pre-network reservation that is released ('released', 400 tokens).
        res_released = await store.reserve(
            "source:s1",
            400,
            source_daily_limit=1000,
            global_daily_limit=1000,
        )
        assert await store.release(res_released) == 400
        assert await store.release(res_released) == 0  # idempotent
        assert await store.settle(res_released, 100) == 0

        # 4. Create an active in-flight reservation ('reserved', 400 tokens).
        # Fits cleanly ONLY because released (400) was excluded (300 + 250 + 400 = 950 <= 1000).
        _res_active = await store.reserve(
            "source:s1",
            400,
            source_daily_limit=1000,
            global_daily_limit=1000,
        )

        # Verify exact totals across all 4 states coexisting in llm_budget_ledger.
        assert await store.daily_total("source", "source:s1") == 950
        assert await store.daily_total("global", GLOBAL_BUDGET_KEY) == 950

        # Remaining headroom is exact 50 tokens: 50 succeeds, then 1 fails.
        _res_exact = await store.reserve(
            "source:s1",
            50,
            source_daily_limit=1000,
            global_daily_limit=1000,
        )
        assert await store.daily_total("source", "source:s1") == 1000
        with pytest.raises(BudgetExceededError) as exc_info:
            await store.reserve(
                "source:s1",
                1,
                source_daily_limit=1000,
                global_daily_limit=1000,
            )
        assert exc_info.value.used == 550  # 300 expired + 250 settled
        assert exc_info.value.reserved == 450  # 400 active + 50 exact
        assert exc_info.value.daily_limit == 1000
    finally:
        await db.close()


async def test_sqlite_budget_store_startup_crash_sweep_marks_reserved_as_expired_and_prunes_old_rows(  # noqa: E501
    tmp_path: Path,
) -> None:
    """Reopening DB after crash marks reserved -> expired (counting against cap) & prunes >30d."""
    db_path = tmp_path / "crash_recovery.db"
    sweep_now = datetime(2026, 12, 10, 9, 30, 0, tzinfo=UTC)

    # Session 1: Create active reservations and historical rows, then close (simulating crash).
    db1 = Database(db_path)
    try:
        await db1.initialize()
        store1 = SqliteTokenBudgetStore(db1, now_utc_fn=lambda: sweep_now)
        crashed_res_id = await store1.reserve(
            "source:crashed",
            800,
            source_daily_limit=1000,
            global_daily_limit=1000,
        )

        def _insert_historical_rows(conn: sqlite3.Connection) -> None:
            old_ts = format_sqlite_utc(datetime(2026, 11, 9, 12, 0, 0, tzinfo=UTC))
            boundary_ts = format_sqlite_utc(datetime(2026, 11, 10, 12, 0, 0, tzinfo=UTC))
            recent_ts = format_sqlite_utc(datetime(2026, 12, 9, 12, 0, 0, tzinfo=UTC))
            rows = [
                # 31 days old (2026-11-09 < cutoff 2026-11-10) -> MUST be pruned.
                (
                    "res_old_settled",
                    "source",
                    "source:old",
                    500,
                    300,
                    "settled",
                    "2026-11-09",
                    old_ts,
                    old_ts,
                ),
                (
                    "res_old_expired",
                    "source",
                    "source:old",
                    400,
                    400,
                    "expired",
                    "2026-11-09",
                    old_ts,
                    old_ts,
                ),
                (
                    "res_old_released",
                    "source",
                    "source:old",
                    200,
                    0,
                    "released",
                    "2026-11-09",
                    old_ts,
                    old_ts,
                ),
                # Exactly 30 days old (2026-11-10 == cutoff) -> MUST be preserved.
                (
                    "res_boundary_30d",
                    "source",
                    "source:keep",
                    500,
                    120,
                    "settled",
                    "2026-11-10",
                    boundary_ts,
                    boundary_ts,
                ),
                # Yesterday -> MUST be preserved.
                (
                    "res_recent",
                    "source",
                    "source:keep",
                    500,
                    220,
                    "settled",
                    "2026-12-09",
                    recent_ts,
                    recent_ts,
                ),
            ]
            conn.executemany(
                """
                INSERT INTO llm_budget_ledger (
                    reservation_id, scope, budget_key, reserved_tokens,
                    settled_tokens, state, day_utc, created_at, settled_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )

        await db1.run(_insert_historical_rows)
    finally:
        await db1.close()

    # Session 2: Reopen same SQLite file and run startup crash sweep.
    db2 = Database(db_path)
    try:
        await db2.initialize()
        store2 = SqliteTokenBudgetStore(db2, now_utc_fn=lambda: sweep_now)

        expired_count, pruned_count = await store2.expire_stale_reservations(
            now=sweep_now,
            prune_older_than_days=30,
        )
        assert expired_count == 2  # source + global rows from crashed_res_id
        assert pruned_count == 3  # 31-day-old settled, expired, and released rows

        # Crashed reservation rows transitioned to expired with settled_tokens == reserved_tokens.
        def _inspect_ledger(conn: sqlite3.Connection) -> tuple[list[dict[str, Any]], set[str]]:
            crashed_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT scope, state, reserved_tokens, settled_tokens, settled_at "
                    "FROM llm_budget_ledger WHERE reservation_id = ? ORDER BY scope",
                    (crashed_res_id,),
                ).fetchall()
            ]
            all_ids = {
                str(r["reservation_id"])
                for r in conn.execute(
                    "SELECT DISTINCT reservation_id FROM llm_budget_ledger"
                ).fetchall()
            }
            return crashed_rows, all_ids

        crashed_rows, remaining_ids = await db2.run(_inspect_ledger)
        assert len(crashed_rows) == 2
        for row in crashed_rows:
            assert row["state"] == "expired"
            assert row["reserved_tokens"] == 800
            assert row["settled_tokens"] == 800
            assert row["settled_at"] == format_sqlite_utc(sweep_now)

        assert "res_old_settled" not in remaining_ids
        assert "res_old_expired" not in remaining_ids
        assert "res_old_released" not in remaining_ids
        assert {"res_boundary_30d", "res_recent", crashed_res_id}.issubset(remaining_ids)

        # Expired rows still count against today's cap (800 already spent -> 300 blocked, 200 ok).
        assert await store2.daily_total("source", "source:crashed") == 800
        assert await store2.daily_total("global", GLOBAL_BUDGET_KEY) == 800
        with pytest.raises(BudgetExceededError):
            await store2.reserve(
                "source:crashed",
                300,
                source_daily_limit=1000,
                global_daily_limit=1000,
            )
        _ok = await store2.reserve(
            "source:crashed",
            200,
            source_daily_limit=1000,
            global_daily_limit=1000,
        )
        assert await store2.daily_total("source", "source:crashed") == 1000

        # Idempotent second sweep (after settling _ok): zero expired, zero pruned.
        await store2.settle(_ok, 100)
        assert await store2.expire_stale_reservations(now=sweep_now, prune_older_than_days=30) == (
            0,
            0,
        )
    finally:
        await db2.close()


async def test_sqlite_budget_store_utc_midnight_charges_reservation_day_and_new_day_starts_at_zero(
    tmp_path: Path,
) -> None:
    """Reserving at 23:59:59Z and settling at 00:00:01Z attributes tokens only to day_1 (B-R2)."""
    db = Database(tmp_path / "midnight.db")
    try:
        await db.initialize()
        current_now = datetime(2026, 12, 9, 23, 59, 59, tzinfo=UTC)
        store = SqliteTokenBudgetStore(db, now_utc_fn=lambda: current_now)

        res_id = await store.reserve(
            "source:midnight",
            1000,
            source_daily_limit=1500,
            global_daily_limit=1500,
        )
        assert await store.daily_total("source", "source:midnight", day_utc="2026-12-09") == 1000

        # Advance UTC clock across midnight into day_2.
        current_now = datetime(2026, 12, 10, 0, 0, 1, tzinfo=UTC)
        assert await store.daily_total("source", "source:midnight") == 0
        assert await store.daily_total("global", GLOBAL_BUDGET_KEY) == 0

        # Settle in-flight reservation after midnight -> MUST post to 2026-12-09, NOT 2026-12-10.
        settled = await store.settle(res_id, 375)
        assert settled == 375

        assert await store.daily_total("source", "source:midnight", day_utc="2026-12-09") == 375
        assert await store.daily_total("global", GLOBAL_BUDGET_KEY, day_utc="2026-12-09") == 375
        assert await store.daily_total("source", "source:midnight", day_utc="2026-12-10") == 0
        assert await store.daily_total("global", GLOBAL_BUDGET_KEY, day_utc="2026-12-10") == 0
        assert await store.daily_total("source", "source:midnight") == 0

        def _check_day_and_settled_at(conn: sqlite3.Connection) -> list[tuple[str, str, int]]:
            rows = conn.execute(
                "SELECT day_utc, settled_at, settled_tokens FROM llm_budget_ledger "
                "WHERE reservation_id = ? ORDER BY scope",
                (res_id,),
            ).fetchall()
            return [
                (str(r["day_utc"]), str(r["settled_at"]), int(r["settled_tokens"])) for r in rows
            ]

        persisted = await db.run(_check_day_and_settled_at)
        assert persisted == [
            ("2026-12-09", "2026-12-10T00:00:01.000000Z", 375),
            ("2026-12-09", "2026-12-10T00:00:01.000000Z", 375),
        ]

        # Day 2 has full fresh capacity.
        day2_res = await store.reserve(
            "source:midnight",
            1500,
            source_daily_limit=1500,
            global_daily_limit=1500,
        )
        assert await store.daily_total("source", "source:midnight") == 1500
        await store.settle(day2_res, 100)
        assert await store.daily_total("source", "source:midnight") == 100
    finally:
        await db.close()


async def test_router_settles_cancelled_and_usage_less_in_flight_calls_to_estimated_prompt_tokens(
    tmp_path: Path,
) -> None:
    """Timeout, usage-less 200, and mid-flight CancelledError settle to estimated_prompt_tokens."""
    db = Database(tmp_path / "router_settlement.db")
    try:
        await db.initialize()
        fixed_now = datetime(2026, 12, 10, 15, 0, 0, tzinfo=UTC)
        store = SqliteTokenBudgetStore(db, now_utc_fn=lambda: fixed_now)

        # (a) Timeout inside transport.invoke -> settled conservatively to estimated_prompt_tokens.
        async def _hang_forever(_inv: FakeInvocation) -> RawLLMOutcome:
            await asyncio.sleep(10.0)
            return RawLLMOutcome(text='{"summary": "never", "count": 0}')

        timeout_messages = [{"role": "user", "content": "Timeout test prompt payload"}]
        expected_timeout_prompt_tokens = estimate_messages_tokens(timeout_messages)
        assert expected_timeout_prompt_tokens > 0

        timeout_router = LLMRouter(
            RouterConfig(
                chains={"repairer": [_make_target("slow-target", timeout_s=0.05, max_tokens=512)]},
                call_deadline_s=0.08,
                pass_backoff_s=0.0,
            ),
            FakeLLM(responses={"slow-target": [_hang_forever]}),
            budget_store=store,
            global_daily_token_budget=50_000,
        )
        with pytest.raises(LLMChainExhaustedError):
            await timeout_router.complete_structured(
                role="repairer",
                messages=timeout_messages,
                response_model=_BudgetSampleOutput,
                budget_key="source:timeout_case",
                daily_token_budget=10_000,
                max_total_attempts=1,
                call_deadline_s=0.08,
            )

        assert await store.daily_total("source", "source:timeout_case") == (
            expected_timeout_prompt_tokens
        )

        # (b) Caller cancels complete_structured mid-flight inside transport.invoke ->
        # CancelledError propagates AND ledger row is 'settled' (NOT stuck 'reserved'!).
        started_evt = asyncio.Event()
        never_released = asyncio.Event()
        cancel_messages = [{"role": "user", "content": "Mid-flight cancellation test prompt"}]
        expected_cancel_prompt_tokens = estimate_messages_tokens(cancel_messages)

        cancel_fake = FakeLLM(
            responses={
                "cancel-target": [
                    FakeScriptedStep(
                        result=RawLLMOutcome(
                            text=json.dumps({"summary": "late", "count": 1}),
                            finish_reason="stop",
                            prompt_tokens=999,
                            completion_tokens=999,
                            total_tokens=1998,
                        ),
                        started_event=started_evt,
                        release_event=never_released,
                    )
                ]
            }
        )
        cancel_router = LLMRouter(
            RouterConfig(
                chains={"analyst": [_make_target("cancel-target", timeout_s=30.0, max_tokens=512)]}
            ),
            cancel_fake,
            budget_store=store,
            global_daily_token_budget=50_000,
        )

        task = asyncio.create_task(
            cancel_router.complete_structured(
                role="analyst",
                messages=cancel_messages,
                response_model=_BudgetSampleOutput,
                budget_key="source:cancel_case",
                daily_token_budget=10_000,
            )
        )
        await started_evt.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert await store.daily_total("source", "source:cancel_case") == (
            expected_cancel_prompt_tokens
        )

        # (c) Usage-less HTTP 200 outcome (zero usage fields) settles to estimated_prompt_tokens.
        usageless_messages = [{"role": "user", "content": "Usage-less HTTP 200 provider reply"}]
        expected_usageless_prompt_tokens = estimate_messages_tokens(usageless_messages)
        usageless_router = LLMRouter(
            RouterConfig(chains={"canary": [_make_target("usageless-target", max_tokens=256)]}),
            FakeLLM(
                responses={
                    "usageless-target": [
                        RawLLMOutcome(
                            text=json.dumps({"summary": "no-usage", "count": 3}),
                            finish_reason="stop",
                            prompt_tokens=0,
                            completion_tokens=0,
                            total_tokens=0,
                        )
                    ]
                }
            ),
            budget_store=store,
            global_daily_token_budget=50_000,
        )
        usageless_res = await usageless_router.complete_structured(
            role="canary",
            messages=usageless_messages,
            response_model=_BudgetSampleOutput,
            budget_key="source:usageless_case",
            daily_token_budget=10_000,
        )
        assert usageless_res.parsed == _BudgetSampleOutput(summary="no-usage", count=3)
        assert await store.daily_total("source", "source:usageless_case") == (
            expected_usageless_prompt_tokens
        )

        # (d) Pre-network deadline expiry between reserve() and transport.invoke() calls release()
        # so zero quota is consumed and state becomes 'released'.
        now_s = 100.0

        def _advancing_clock() -> float:
            return now_s

        class _ClockAdvancingStore:
            """Delegates to SQLite store and advances router clock past deadline during reserve."""

            async def reserve(
                self,
                budget_key: str,
                estimated_tokens: int,
                *,
                source_daily_limit: int | None,
                global_daily_limit: int | None,
            ) -> str:
                nonlocal now_s
                res_id = await store.reserve(
                    budget_key,
                    estimated_tokens,
                    source_daily_limit=source_daily_limit,
                    global_daily_limit=global_daily_limit,
                )
                now_s += 60.0  # Exceed deadline strictly before transport.invoke runs!
                return res_id

            async def settle(self, reservation_id: str, actual_tokens: int) -> int:
                return await store.settle(reservation_id, actual_tokens)

            async def release(self, reservation_id: str) -> int:
                return await store.release(reservation_id)

            async def daily_total(
                self,
                scope: Any,
                budget_key: str,
                *,
                day_utc: str | None = None,
            ) -> int:
                return await store.daily_total(scope, budget_key, day_utc=day_utc)

        pre_net_fake = FakeLLM(
            responses={"pre-net-target": [RawLLMOutcome(text='{"summary": "nope", "count": 0}')]}
        )
        pre_net_router = LLMRouter(
            RouterConfig(
                chains={"canary": [_make_target("pre-net-target", max_tokens=256)]},
                call_deadline_s=5.0,
            ),
            pre_net_fake,
            clock=_advancing_clock,
            budget_store=_ClockAdvancingStore(),
            global_daily_token_budget=50_000,
        )
        with pytest.raises(LLMChainExhaustedError):
            await pre_net_router.complete_structured(
                role="canary",
                messages=[{"role": "user", "content": "Expired before network"}],
                response_model=_BudgetSampleOutput,
                budget_key="source:pre_net_case",
                daily_token_budget=10_000,
                call_deadline_s=5.0,
            )
        assert pre_net_fake.call_count == 0
        assert await store.daily_total("source", "source:pre_net_case") == 0

        # Verify ZERO 'reserved' rows remain in llm_budget_ledger and exact per-case states.
        def _inspect_all_rows(conn: sqlite3.Connection) -> tuple[int, dict[str, tuple[str, int]]]:
            reserved_cnt_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM llm_budget_ledger WHERE state = 'reserved'"
            ).fetchone()
            assert reserved_cnt_row is not None
            source_states: dict[str, tuple[str, int]] = {}
            for row in conn.execute(
                "SELECT budget_key, state, settled_tokens FROM llm_budget_ledger "
                "WHERE scope = 'source'"
            ).fetchall():
                source_states[str(row["budget_key"])] = (
                    str(row["state"]),
                    int(row["settled_tokens"]),
                )
            return int(reserved_cnt_row["cnt"]), source_states

        reserved_remaining, states_by_key = await db.run(_inspect_all_rows)
        assert reserved_remaining == 0
        assert states_by_key == {
            "source:timeout_case": ("settled", expected_timeout_prompt_tokens),
            "source:cancel_case": ("settled", expected_cancel_prompt_tokens),
            "source:usageless_case": ("settled", expected_usageless_prompt_tokens),
            "source:pre_net_case": ("released", 0),
        }
        assert await store.daily_total("global", GLOBAL_BUDGET_KEY) == (
            expected_timeout_prompt_tokens
            + expected_cancel_prompt_tokens
            + expected_usageless_prompt_tokens
        )
    finally:
        await db.close()


async def test_router_rejects_passing_both_budget_tracker_and_budget_store(
    tmp_path: Path,
) -> None:
    """Supplying both budget_tracker and budget_store raises ValueError (B-R2)."""
    config = RouterConfig(chains={"canary": [_make_target("primary")]})
    fake = FakeLLM(
        responses={
            "primary": [
                RawLLMOutcome(
                    text=json.dumps({"summary": "ok", "count": 1}),
                    finish_reason="stop",
                    prompt_tokens=40,
                    completion_tokens=20,
                    total_tokens=60,
                )
            ]
        }
    )

    tracker = TokenBudgetTracker()
    mem_store = InMemoryTokenBudgetStore()
    with pytest.raises(ValueError, match="budget_tracker.*budget_store"):
        LLMRouter(config, fake, budget_tracker=tracker, budget_store=mem_store)

    db = Database(tmp_path / "both_rejected.db")
    try:
        await db.initialize()
        sql_store = SqliteTokenBudgetStore(db)
        with pytest.raises(ValueError, match="budget_tracker.*budget_store"):
            LLMRouter(config, fake, budget_tracker=tracker, budget_store=sql_store)

        # Single store works cleanly: SqliteTokenBudgetStore has budget_tracker == None.
        router_sql = LLMRouter(
            config,
            fake,
            budget_store=sql_store,
            global_daily_token_budget=1000,
        )
        assert router_sql.budget_store is sql_store
        assert router_sql.budget_tracker is None
        assert router_sql.global_daily_token_budget == 1000

        # Global daily budget is enforced even when per-source daily_token_budget is None.
        res = await router_sql.complete_structured(
            role="canary",
            messages=[{"role": "user", "content": "global only"}],
            response_model=_BudgetSampleOutput,
            budget_key="source:any",
            daily_token_budget=None,
            max_tokens=200,
        )
        assert res.parsed == _BudgetSampleOutput(summary="ok", count=1)
        assert await sql_store.daily_total("global", GLOBAL_BUDGET_KEY) == 60
        assert await sql_store.daily_total("source", "source:any") == 0

        # Invalid global_daily_token_budget values are rejected.
        with pytest.raises(ValueError):
            LLMRouter(config, fake, global_daily_token_budget=-1)
        with pytest.raises(ValueError):
            LLMRouter(config, fake, global_daily_token_budget=True)
    finally:
        await db.close()

    # Passing budget_tracker alone wraps it in InMemoryTokenBudgetStore and preserves property.
    router_mem = LLMRouter(config, fake, budget_tracker=tracker)
    assert router_mem.budget_tracker is tracker
    assert isinstance(router_mem.budget_store, InMemoryTokenBudgetStore)
    assert router_mem.budget_store.tracker is tracker


async def test_in_memory_budget_store_supports_global_cap_release_and_utc_midnight() -> None:
    """InMemoryTokenBudgetStore matches SqliteTokenBudgetStore semantics across all operations."""
    current_day = date(2026, 12, 9)
    store = InMemoryTokenBudgetStore(today_utc_fn=lambda: current_day)
    assert isinstance(store, TokenBudgetStore)

    # Reject passing both tracker and today_utc_fn.
    with pytest.raises(ValueError):
        InMemoryTokenBudgetStore(tracker=TokenBudgetTracker(), today_utc_fn=lambda: current_day)

    # Atomic check across source and global caps (failed global leaves source untouched).
    r1 = await store.reserve(
        "source:a",
        600,
        source_daily_limit=1000,
        global_daily_limit=900,
    )
    with pytest.raises(BudgetExceededError) as exc_info:
        await store.reserve(
            "source:b",
            400,
            source_daily_limit=1000,
            global_daily_limit=900,
        )
    assert exc_info.value.budget_key == GLOBAL_BUDGET_KEY
    assert await store.daily_total("source", "source:b") == 0
    assert await store.daily_total("global", GLOBAL_BUDGET_KEY) == 600

    # Release excludes released tokens from both source and global totals.
    r_rel = await store.reserve(
        "source:b",
        250,
        source_daily_limit=1000,
        global_daily_limit=900,
    )
    assert await store.daily_total("global", GLOBAL_BUDGET_KEY) == 850
    assert await store.release(r_rel) == 250
    assert await store.release(r_rel) == 0
    assert await store.daily_total("source", "source:b") == 0
    assert await store.daily_total("global", GLOBAL_BUDGET_KEY) == 600

    # Cross midnight: settling r1 credits 2026-12-09 only, leaving 2026-12-10 at 0.
    current_day = date(2026, 12, 10)
    assert await store.settle(r1, 180) == 180
    assert await store.daily_total("source", "source:a", day_utc="2026-12-09") == 180
    assert await store.daily_total("global", GLOBAL_BUDGET_KEY, day_utc="2026-12-09") == 180
    assert await store.daily_total("source", "source:a") == 0
    assert await store.daily_total("global", GLOBAL_BUDGET_KEY) == 0

    # Requiring at least one limit prevents silent unbudgeted reservations.
    with pytest.raises(ValueError):
        await store.reserve(
            "source:a",
            100,
            source_daily_limit=None,
            global_daily_limit=None,
        )


async def test_sqlite_budget_store_validation_and_global_router_cap_rejection(
    tmp_path: Path,
) -> None:
    """SqliteTokenBudgetStore validates inputs strictly and router blocks global overspend."""
    db = Database(tmp_path / "validation.db")
    try:
        await db.initialize()
        fixed_now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
        store = SqliteTokenBudgetStore(db, now_utc_fn=lambda: fixed_now)

        # Invalid arguments rejected without writing any rows.
        with pytest.raises(ValueError):
            await store.reserve("   ", 10, source_daily_limit=100, global_daily_limit=None)
        with pytest.raises(ValueError):
            await store.reserve("source:s", -1, source_daily_limit=100, global_daily_limit=None)
        with pytest.raises(ValueError):
            await store.reserve("source:s", True, source_daily_limit=100, global_daily_limit=None)
        with pytest.raises(ValueError):
            await store.reserve("source:s", 10, source_daily_limit=None, global_daily_limit=None)
        with pytest.raises(ValueError):
            await store.settle("res_1", True)
        with pytest.raises(ValueError):
            await store.release("   ")
        with pytest.raises(ValueError):
            await store.daily_total("invalid", "source:s")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            await store.daily_total("source", "source:s", day_utc="2026-12-9")
        with pytest.raises(ValueError):
            await store.expire_stale_reservations(now=datetime(2026, 12, 10, 12, 0, 0))
        with pytest.raises(ValueError):
            await store.expire_stale_reservations(prune_older_than_days=-1)
        with pytest.raises(ValueError):
            await store.expire_stale_reservations(prune_older_than_days=True)

        # Negative actual_tokens clamps cleanly to 0 on settle.
        res_neg = await store.reserve(
            "source:clamp",
            200,
            source_daily_limit=1000,
            global_daily_limit=1000,
        )
        assert await store.settle(res_neg, -50) == 0
        assert await store.daily_total("source", "source:clamp") == 0
        assert await store.daily_total("global", GLOBAL_BUDGET_KEY) == 0

        # Router blocks call BEFORE touching transport when global cap would be exceeded.
        fake = FakeLLM(
            responses={
                "primary": [
                    RawLLMOutcome(
                        text=json.dumps({"summary": "should-not-run", "count": 1}),
                        finish_reason="stop",
                        prompt_tokens=10,
                        completion_tokens=10,
                        total_tokens=20,
                    )
                ]
            }
        )
        router = LLMRouter(
            RouterConfig(chains={"canary": [_make_target("primary", max_tokens=500)]}),
            fake,
            budget_store=store,
            global_daily_token_budget=400,
        )
        with pytest.raises(BudgetExceededError) as exc_info:
            await router.complete_structured(
                role="canary",
                messages=[{"role": "user", "content": "Exceeds global cap"}],
                response_model=_BudgetSampleOutput,
                budget_key="source:high_source_cap",
                daily_token_budget=10_000,
                max_tokens=500,
            )
        assert exc_info.value.budget_key == GLOBAL_BUDGET_KEY
        assert fake.call_count == 0
        assert await store.daily_total("source", "source:high_source_cap") == 0
        assert await store.daily_total("global", GLOBAL_BUDGET_KEY) == 0
    finally:
        await db.close()


async def test_app_startup_expires_stale_llm_budget_reservations(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """FastAPI lifespan expires stranded 'reserved' rows to 'expired' counting toward daily cap."""
    tmp_db = tmp_path / "app_startup_budget.db"

    # Seed DB with a stranded 'reserved' reservation (simulating a prior process crash),
    # a normally 'settled' reservation, and an old (>30d) terminal row to confirm pruning.
    seed_db = Database(tmp_db)
    try:
        await seed_db.initialize()
        seed_store = SqliteTokenBudgetStore(seed_db)

        crashed_res_id = await seed_store.reserve(
            "source:startup_crashed",
            750,
            source_daily_limit=1000,
            global_daily_limit=2000,
        )
        settled_res_id = await seed_store.reserve(
            "source:startup_settled",
            200,
            source_daily_limit=1000,
            global_daily_limit=2000,
        )
        assert await seed_store.settle(settled_res_id, 120) == 120

        def _seed_old_row_and_read_day(conn: sqlite3.Connection) -> str:
            old_ts = format_sqlite_utc(datetime(2020, 1, 1, 12, 0, 0, tzinfo=UTC))
            conn.execute(
                """
                INSERT INTO llm_budget_ledger (
                    reservation_id, scope, budget_key, reserved_tokens,
                    settled_tokens, state, day_utc, created_at, settled_at
                ) VALUES (
                    'res_ancient_settled', 'source', 'source:ancient',
                    500, 300, 'settled', '2020-01-01', ?, ?
                )
                """,
                (old_ts, old_ts),
            )
            day_row = conn.execute(
                "SELECT day_utc FROM llm_budget_ledger WHERE reservation_id = ? LIMIT 1",
                (crashed_res_id,),
            ).fetchone()
            assert day_row is not None
            return str(day_row["day_utc"])

        reserved_day_utc = await seed_db.run(_seed_old_row_and_read_day)
    finally:
        await seed_db.close()

    app = create_app(db_path=tmp_db)
    with caplog.at_level(logging.WARNING, logger="faren.api.app"):
        async with app.router.lifespan_context(app):

            def _inspect_ledger(
                conn: sqlite3.Connection,
            ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int, int]:
                crashed_rows = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT scope, budget_key, state, reserved_tokens,
                               settled_tokens, settled_at, day_utc
                        FROM llm_budget_ledger
                        WHERE reservation_id = ?
                        ORDER BY scope
                        """,
                        (crashed_res_id,),
                    ).fetchall()
                ]
                settled_rows = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT scope, state, reserved_tokens, settled_tokens
                        FROM llm_budget_ledger
                        WHERE reservation_id = ?
                        ORDER BY scope
                        """,
                        (settled_res_id,),
                    ).fetchall()
                ]
                reserved_cnt_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM llm_budget_ledger WHERE state = 'reserved'"
                ).fetchone()
                ancient_cnt_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM llm_budget_ledger "
                    "WHERE reservation_id = 'res_ancient_settled'"
                ).fetchone()
                assert reserved_cnt_row is not None and ancient_cnt_row is not None
                return (
                    crashed_rows,
                    settled_rows,
                    int(reserved_cnt_row["cnt"]),
                    int(ancient_cnt_row["cnt"]),
                )

            (
                crashed_rows,
                settled_rows,
                reserved_remaining,
                ancient_remaining,
            ) = await app.state.db.run(_inspect_ledger)
            assert len(crashed_rows) == 2
            for row in crashed_rows:
                assert row["state"] == "expired"
                assert row["reserved_tokens"] == 750
                assert row["settled_tokens"] == row["reserved_tokens"]
                assert row["settled_at"] is not None
                assert row["day_utc"] == reserved_day_utc

            assert reserved_remaining == 0
            assert ancient_remaining == 0

            assert len(settled_rows) == 2
            for row in settled_rows:
                assert row["state"] == "settled"
                assert row["settled_tokens"] == 120

            # Startup attaches SqliteTokenBudgetStore on app.state bound to the live Database.
            budget_store = app.state.llm_budget_store
            assert isinstance(budget_store, SqliteTokenBudgetStore)
            assert budget_store.db is app.state.db

            # Expired rows count toward both source and global daily totals and enforce daily caps.
            assert (
                await budget_store.daily_total(
                    "source", "source:startup_crashed", day_utc=reserved_day_utc
                )
                == 750
            )
            assert (
                await budget_store.daily_total(
                    "global", GLOBAL_BUDGET_KEY, day_utc=reserved_day_utc
                )
                == 870
            )
            assert await budget_store.daily_total("source", "source:startup_crashed") == 750
            assert await budget_store.daily_total("global", GLOBAL_BUDGET_KEY) == 870

            with pytest.raises(BudgetExceededError) as exc_info:
                await budget_store.reserve(
                    "source:startup_crashed",
                    300,
                    source_daily_limit=1000,
                    global_daily_limit=2000,
                )
            assert exc_info.value.budget_key == "source:startup_crashed"
            assert exc_info.value.used == 750
            assert exc_info.value.reserved == 0
            assert exc_info.value.daily_limit == 1000

    assert app.state.llm_budget_store is None
    assert any("llm_budget_ledger" in rec.message for rec in caplog.records)

    # create_app() initializes app.state.llm_budget_store=None without touching disk pre-lifespan.
    unstarted_db = tmp_path / "unstarted.db"
    unstarted_app = create_app(db_path=unstarted_db)
    assert unstarted_app.state.llm_budget_store is None
    assert not unstarted_db.exists()
