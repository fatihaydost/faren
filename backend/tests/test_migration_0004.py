"""Tests for crash-safe foreign_keys_off migration runner and 0004_graduation_explorer.sql."""

from __future__ import annotations

import re
import shutil
import sqlite3
from pathlib import Path

import pytest

from faren.storage.db import (
    DEFAULT_MIGRATIONS_DIR,
    get_journal_mode,
    get_schema_version,
    open_connection,
    run_migrations,
)

_TS = "2026-12-10T10:00:00.000000Z"
_TS2 = "2026-12-10T10:05:00.000000Z"


def _copy_migrations_up_to_0003(dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("0001_initial.sql", "0002_core_tables.sql", "0003_llm_budget.sql"):
        shutil.copy2(DEFAULT_MIGRATIONS_DIR / name, dest / name)
    return dest


def _copy_migrations_up_to_0004(dest: Path) -> Path:
    _copy_migrations_up_to_0003(dest)
    shutil.copy2(
        DEFAULT_MIGRATIONS_DIR / "0004_graduation_explorer.sql",
        dest / "0004_graduation_explorer.sql",
    )
    return dest


def _strip_sql_comments_and_strings(sql: str) -> str:
    return re.sub(
        r"--[^\n]*|/\*.*?\*/|'(?:''|[^'])*'",
        lambda match: " '' " if match.group(0).startswith("'") else " ",
        sql,
        flags=re.DOTALL,
    )


def _populate_0003_database(conn: sqlite3.Connection) -> dict[str, int]:
    """Insert linked rows across sources and all 5 child tables plus 0003 tables."""
    # Source 1: active_spec_version = 2 (has both v1 and v2 to verify backfill picks active version)
    conn.execute(
        """
        INSERT INTO sources (
            source_id, name, active_spec_version, graduation_state, health_state,
            baseline_established, consecutive_suspect_runs, last_healthy_bundle_id,
            last_run_at, last_healthy_at, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "src-1",
            "Scholarships",
            2,
            "scripted",
            "healthy",
            1,
            0,
            "bnd-1",
            _TS2,
            _TS2,
            _TS,
            _TS2,
        ),
    )
    # Source 2: active_spec_version = 1
    conn.execute(
        """
        INSERT INTO sources (
            source_id, name, active_spec_version, graduation_state, health_state,
            baseline_established, consecutive_suspect_runs, last_healthy_bundle_id,
            last_run_at, last_healthy_at, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "src-2",
            "Faculty News",
            1,
            "probation",
            "suspect",
            0,
            1,
            None,
            _TS,
            None,
            _TS,
            _TS,
        ),
    )

    # Child table 1: source_specs (3 rows across 2 sources)
    conn.execute(
        """
        INSERT INTO source_specs (source_id, version, spec_json, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (
            "src-1",
            1,
            '{"fetch_plan": {"seed_urls": ["https://old.example.org/v1"]}}',
            _TS,
        ),
    )
    conn.execute(
        """
        INSERT INTO source_specs (source_id, version, spec_json, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (
            "src-1",
            2,
            '{"fetch_plan": {"seed_urls": ["https://example.org/scholarships"]}}',
            _TS2,
        ),
    )
    conn.execute(
        """
        INSERT INTO source_specs (source_id, version, spec_json, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (
            "src-2",
            1,
            '{"fetch_plan": {"seed_urls": ["https://example.org/news"]}}',
            _TS,
        ),
    )

    # Child table 2: snapshots (2 rows)
    conn.execute(
        """
        INSERT INTO snapshots (bundle_id, source_id, fetched_at, bundle_json, pinned)
        VALUES (?, ?, ?, ?, ?)
        """,
        ("bnd-1", "src-1", _TS2, '{"bundle_id": "bnd-1"}', 1),
    )
    conn.execute(
        """
        INSERT INTO snapshots (bundle_id, source_id, fetched_at, bundle_json, pinned)
        VALUES (?, ?, ?, ?, ?)
        """,
        ("bnd-2", "src-2", _TS, '{"bundle_id": "bnd-2"}', 0),
    )

    # Child table 3: records (3 rows)
    conn.execute(
        """
        INSERT INTO records (source_id, record_key, data_json, status, first_seen, last_seen)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        ("src-1", "SCH-1", '{"id": "SCH-1", "title": "Grant A"}', "active", _TS, _TS2),
    )
    conn.execute(
        """
        INSERT INTO records (source_id, record_key, data_json, status, first_seen, last_seen)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        ("src-1", "SCH-2", '{"id": "SCH-2", "title": "Grant B"}', "gone", _TS, _TS),
    )
    conn.execute(
        """
        INSERT INTO records (source_id, record_key, data_json, status, first_seen, last_seen)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        ("src-2", "NEWS-1", '{"id": "NEWS-1", "title": "Notice"}', "active", _TS, _TS),
    )

    # Child table 4: runs (2 rows)
    conn.execute(
        """
        INSERT INTO runs (
            run_id, source_id, spec_version, status, started_at, finished_at,
            duration_ms, records_extracted, changes_detected, llm_calls, total_tokens,
            health_metrics_json, error_message
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("run-1", "src-1", 2, "ok", _TS, _TS2, 125.5, 2, 1, 0, 0, "{}", None),
    )
    conn.execute(
        """
        INSERT INTO runs (
            run_id, source_id, spec_version, status, started_at, finished_at,
            duration_ms, records_extracted, changes_detected, llm_calls, total_tokens,
            health_metrics_json, error_message
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("run-2", "src-2", 1, "quarantined", _TS, _TS, 90.0, 1, 0, 0, 0, "{}", "churn"),
    )

    # Child table 5: change_events (3 rows referencing both sources and runs)
    conn.execute(
        """
        INSERT INTO change_events (
            event_id, source_id, run_id, record_key, kind, changed_fields_json,
            before_json, after_json, quarantined, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("evt-1", "src-1", "run-1", "SCH-1", "new", "[]", None, '{"id": "SCH-1"}', 0, _TS2),
    )
    conn.execute(
        """
        INSERT INTO change_events (
            event_id, source_id, run_id, record_key, kind, changed_fields_json,
            before_json, after_json, quarantined, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("evt-2", "src-1", "run-1", "SCH-2", "gone", "[]", '{"id": "SCH-2"}', None, 0, _TS2),
    )
    conn.execute(
        """
        INSERT INTO change_events (
            event_id, source_id, run_id, record_key, kind, changed_fields_json,
            before_json, after_json, quarantined, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("evt-3", "src-2", "run-2", "NEWS-1", "new", "[]", None, '{"id": "NEWS-1"}', 1, _TS),
    )

    conn.commit()
    return {
        "sources": 2,
        "source_specs": 3,
        "snapshots": 2,
        "records": 3,
        "runs": 2,
        "change_events": 3,
    }


def _read_table_counts(conn: sqlite3.Connection, tables: tuple[str, ...]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for table in tables:
        row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        assert row is not None
        counts[table] = int(row[0])
    return counts


def _read_fk_pragma(conn: sqlite3.Connection) -> int:
    row = conn.execute("PRAGMA foreign_keys;").fetchone()
    assert row is not None
    return int(row[0])


def test_migration_0004_sql_contains_no_tx_or_pragma_statements(tmp_path: Path) -> None:
    migration_path = DEFAULT_MIGRATIONS_DIR / "0004_graduation_explorer.sql"
    assert migration_path.is_file(), "0004_graduation_explorer.sql must exist"

    sql = migration_path.read_text(encoding="utf-8")
    header_lines = [line.strip() for line in sql.splitlines() if line.strip()]
    assert header_lines[0] == "-- faren:foreign_keys_off"

    executable_sql = _strip_sql_comments_and_strings(sql)
    assert re.search(r"\b(BEGIN|COMMIT|ROLLBACK)\b", executable_sql, re.IGNORECASE) is None
    assert (
        re.search(
            r"\bPRAGMA\s+(?:[A-Za-z_][A-Za-z0-9_]*\s*\.\s*)?FOREIGN_KEYS\b",
            executable_sql,
            re.IGNORECASE,
        )
        is None
    )

    # Runner must reject any -- faren:foreign_keys_off migration containing forbidden statements.
    for idx, forbidden_sql in enumerate(
        (
            "-- faren:foreign_keys_off\nBEGIN;\nCREATE TABLE t (id INT);\n",
            "-- faren:foreign_keys_off\nCREATE TABLE t (id INT);\nCOMMIT;\n",
            "-- faren:foreign_keys_off\nROLLBACK;\n",
            "-- faren:foreign_keys_off\nEND TRANSACTION;\n",
            "-- faren:foreign_keys_off\nEND /* comment */ TRANSACTION;\n",
            "-- faren:foreign_keys_off\npragma foreign_keys = off;\nCREATE TABLE t (id INT);\n",
            "-- faren:foreign_keys_off\nPRAGMA main.foreign_keys = ON;\n",
            '-- faren:foreign_keys_off\nPRAGMA "main".foreign_keys = ON;\n',
            "-- faren:foreign_keys_off\nPRAGMA `main`.foreign_keys = ON;\n",
            "-- faren:foreign_keys_off\nPRAGMA [main].foreign_keys = ON;\n",
            '-- faren:foreign_keys_off\nPRAGMA "main"."foreign_keys" = ON;\n',
            "-- faren:foreign_keys_off\nPRAGMA 'foreign_keys' = ON;\n",
            # Quote/comment characters inside double-quoted identifiers must not desync scanning.
            '-- faren:foreign_keys_off\nCREATE TABLE "t\'--/*" (id INT);\nBEGIN;\n',
        ),
        start=1,
    ):
        db_path = tmp_path / f"reject_{idx}.db"
        mig_dir = _copy_migrations_up_to_0003(tmp_path / f"migs_reject_{idx}")
        conn = open_connection(db_path)
        try:
            run_migrations(conn, migrations_dir=mig_dir)
            (mig_dir / "0004_bad.sql").write_text(forbidden_sql, encoding="utf-8")
            with pytest.raises((ValueError, RuntimeError)):
                run_migrations(conn, migrations_dir=mig_dir)
            assert get_schema_version(conn) == "0003_llm_budget.sql"
            assert _read_fk_pragma(conn) == 1
            assert conn.autocommit is False
            assert not (tmp_path / f"reject_{idx}.db.pre-0004.bak").exists()
        finally:
            conn.close()

    # Comments, string literals, quoted identifiers, and non-keyword identifiers are allowed.
    ok_dir = _copy_migrations_up_to_0003(tmp_path / "migs_comment_ok")
    (ok_dir / "0004_comment_only.sql").write_text(
        "-- leading descriptive comment\n"
        "-- faren:foreign_keys_off\n"
        "-- Do not use BEGIN, COMMIT, ROLLBACK, END TRANSACTION, or PRAGMA foreign_keys here.\n"
        "CREATE TABLE comment_ok (\n"
        "    id INTEGER PRIMARY KEY,\n"
        "    begin_at TEXT,\n"
        "    commit_sha TEXT,\n"
        "    rollback_reason TEXT,\n"
        '    "commit" TEXT,\n'
        '    "begin" TEXT,\n'
        '    "col\'with--comment" TEXT,\n'
        "    note TEXT NOT NULL\n"
        ");\n"
        "INSERT INTO comment_ok (id, begin_at, commit_sha, rollback_reason, note)\n"
        "VALUES (\n"
        "    1,\n"
        "    '2026-12-10',\n"
        "    'abc123',\n"
        "    'none',\n"
        "    CASE WHEN 1 = 1 THEN 'commit -- not a comment' END\n"
        ");\n",
        encoding="utf-8",
    )
    ok_conn = open_connection(tmp_path / "comment_ok.db")
    try:
        applied = run_migrations(ok_conn, migrations_dir=ok_dir)
        assert applied[-1] == "0004_comment_only.sql"
        assert _read_fk_pragma(ok_conn) == 1
        assert ok_conn.autocommit is False
    finally:
        ok_conn.close()


def test_migration_0004_preserves_all_child_rows_on_populated_db(tmp_path: Path) -> None:
    db_path = tmp_path / "faren.db"
    migs_0003 = _copy_migrations_up_to_0003(tmp_path / "migs_0003")

    conn = open_connection(db_path)
    try:
        assert get_journal_mode(conn) == "wal"
        assert _read_fk_pragma(conn) == 1
        assert run_migrations(conn, migrations_dir=migs_0003) == [
            "0001_initial.sql",
            "0002_core_tables.sql",
            "0003_llm_budget.sql",
        ]

        expected_counts = _populate_0003_database(conn)
        core_tables = (
            "sources",
            "source_specs",
            "snapshots",
            "records",
            "runs",
            "change_events",
        )
        assert _read_table_counts(conn, core_tables) == expected_counts
        # Confirm WAL file holds live uncheckpointed frames right before 0004 backup (Fable n1).
        wal_path = tmp_path / "faren.db-wal"
        assert wal_path.is_file() and wal_path.stat().st_size > 0

        # Apply real 0004_graduation_explorer.sql (scoped to 0001..0004 to isolate from 0005+).
        migs_0004 = _copy_migrations_up_to_0004(tmp_path / "migs_0004")
        applied = run_migrations(conn, migrations_dir=migs_0004)
        assert applied == ["0004_graduation_explorer.sql"]
        assert get_schema_version(conn) == "0004_graduation_explorer.sql"
        assert conn.autocommit is False
        assert _read_fk_pragma(conn) == 1
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []

        # Exact row counts preserved across sources + ALL 5 child tables (zero CASCADE loss).
        assert _read_table_counts(conn, core_tables) == expected_counts

        # Verify backfilled columns on migrated sources.
        src1 = conn.execute(
            """
            SELECT seed_url, active_spec_version, schema_locked,
                   probation_verified_runs, probation_required_runs
            FROM sources WHERE source_id = 'src-1'
            """
        ).fetchone()
        assert src1 is not None
        assert src1["seed_url"] == "https://example.org/scholarships"
        assert src1["active_spec_version"] == 2
        assert src1["schema_locked"] == 1
        assert src1["probation_verified_runs"] == 0
        assert src1["probation_required_runs"] == 2

        src2 = conn.execute(
            """
            SELECT seed_url, active_spec_version, schema_locked,
                   probation_verified_runs, probation_required_runs
            FROM sources WHERE source_id = 'src-2'
            """
        ).fetchone()
        assert src2 is not None
        assert src2["seed_url"] == "https://example.org/news"
        assert src2["active_spec_version"] == 1
        assert src2["schema_locked"] == 1

        # Verify required indexes exist.
        indexes = {
            str(row["name"])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert {
            "idx_runs_source_started",
            "idx_explore_sessions_source_created",
            "idx_explore_sessions_state",
            "idx_probation_verifications_lookup",
            "idx_probation_verifications_source_created",
        }.issubset(indexes)

        # New exploring source with active_spec_version = NULL inserts cleanly; schema_locked=0.
        conn.execute(
            """
            INSERT INTO sources (
                source_id, name, seed_url, active_spec_version, graduation_state, health_state,
                created_at, updated_at
            ) VALUES (?, ?, ?, NULL, 'exploring', 'healthy', ?, ?)
            """,
            ("src-exploring", "New Exploring", "https://example.org/new", _TS2, _TS2),
        )
        new_src = conn.execute(
            "SELECT active_spec_version, schema_locked, probation_verified_runs, "
            "probation_required_runs FROM sources WHERE source_id = 'src-exploring'"
        ).fetchone()
        assert new_src is not None
        assert new_src["active_spec_version"] is None
        assert new_src["schema_locked"] == 0
        assert new_src["probation_verified_runs"] == 0
        assert new_src["probation_required_runs"] == 2

        # Widened runs.status accepts 'sandbox_unavailable'.
        conn.execute(
            """
            INSERT INTO runs (
                run_id, source_id, spec_version, status, started_at, finished_at
            ) VALUES (?, ?, ?, 'sandbox_unavailable', ?, ?)
            """,
            ("run-3", "src-1", 2, _TS2, _TS2),
        )

        # explore_sessions inserts cleanly with expected defaults and constraints.
        conn.execute(
            """
            INSERT INTO explore_sessions (
                session_id, source_id, state, seed_url, snapshot_bundle_id, created_at, updated_at
            ) VALUES (?, ?, 'awaiting_approval', ?, ?, ?, ?)
            """,
            ("sess-1", "src-exploring", "https://example.org/new", "bnd-1", _TS2, _TS2),
        )
        sess = conn.execute(
            "SELECT confirm_schema_reset, preview_record_count, turns_used, total_tokens, "
            "trace_json FROM explore_sessions WHERE session_id = 'sess-1'"
        ).fetchone()
        assert sess is not None
        assert sess["confirm_schema_reset"] == 0
        assert sess["preview_record_count"] == 0
        assert sess["turns_used"] == 0
        assert sess["total_tokens"] == 0
        assert sess["trace_json"] == "[]"

        # probation_verifications accepts run_id = NULL (verification-only replay, Fable n4).
        conn.execute(
            """
            INSERT INTO probation_verifications (
                verification_id, source_id, spec_version, run_id, bundle_id,
                record_set_fingerprint, outcome, overlap_score, grounded_canary_count,
                used_distinct_model, created_at
            ) VALUES (?, ?, ?, NULL, ?, ?, 'verified', 0.8, 5, 1, ?)
            """,
            ("ver-1", "src-2", 1, "bnd-2", "fp-abc123", _TS2),
        )
        conn.commit()
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []

        # Verify key CHECK constraints on rebuilt/new tables.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO sources (
                    source_id, name, seed_url, active_spec_version, graduation_state,
                    health_state, created_at, updated_at
                ) VALUES ('bad-v', 'Bad', 'https://example.org/x', 0, 'exploring', 'healthy', ?, ?)
                """,
                (_TS2, _TS2),
            )
        conn.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO probation_verifications (
                    verification_id, source_id, spec_version, run_id, bundle_id,
                    record_set_fingerprint, outcome, overlap_score, created_at
                ) VALUES ('ver-bad', 'src-2', 1, NULL, NULL, 'fp-1', 'verified', 1.5, ?)
                """,
                (_TS2,),
            )
        conn.rollback()

        # Verify WAL-consistent pre-0004 backup file directly in SQLite (Fable n1).
        backup_path = tmp_path / "faren.db.pre-0004.bak"
        assert backup_path.is_file()
        leftover_tmps = [p for p in tmp_path.iterdir() if ".tmp" in p.name]
        assert leftover_tmps == []

        bak_conn = sqlite3.connect(backup_path)
        try:
            assert get_schema_version(bak_conn) == "0003_llm_budget.sql"
            assert _read_table_counts(bak_conn, core_tables) == expected_counts
            # Pre-migration sources table did not yet have seed_url column.
            bak_cols = {
                str(row[1]) for row in bak_conn.execute("PRAGMA table_info(sources);").fetchall()
            }
            assert "seed_url" not in bak_cols
        finally:
            bak_conn.close()

        # Verify post-0004 ON DELETE CASCADE / SET NULL integrity from rebuilt runs & sources.
        conn.execute(
            """
            INSERT INTO probation_verifications (
                verification_id, source_id, spec_version, run_id, bundle_id,
                record_set_fingerprint, outcome, created_at
            ) VALUES ('ver-run1', 'src-1', 2, 'run-1', 'bnd-1', 'fp-run1', 'verified', ?)
            """,
            (_TS2,),
        )
        conn.commit()

        # Deleting run-1 cascades to its change_events and run-linked probation_verification.
        conn.execute("DELETE FROM runs WHERE run_id = 'run-1'")
        conn.commit()
        assert (
            conn.execute("SELECT COUNT(*) FROM change_events WHERE run_id = 'run-1'").fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM probation_verifications WHERE verification_id = 'ver-run1'"
            ).fetchone()[0]
            == 0
        )
        assert conn.execute("SELECT COUNT(*) FROM runs WHERE run_id = 'run-3'").fetchone()[0] == 1

        # Deleting src-1 cascades to child tables and clears explore_sessions.snapshot_bundle_id.
        conn.execute("DELETE FROM sources WHERE source_id = 'src-1'")
        conn.commit()
        for child_table in ("source_specs", "snapshots", "records", "runs", "change_events"):
            remaining = conn.execute(
                f"SELECT COUNT(*) FROM {child_table} WHERE source_id = 'src-1'"
            ).fetchone()
            assert remaining is not None and int(remaining[0]) == 0
        sess_after = conn.execute(
            "SELECT snapshot_bundle_id FROM explore_sessions WHERE session_id = 'sess-1'"
        ).fetchone()
        assert sess_after is not None and sess_after["snapshot_bundle_id"] is None

        # Deleting src-exploring & src-2 cascades to explore_sessions and probation_verifications.
        conn.execute("DELETE FROM sources WHERE source_id IN ('src-exploring', 'src-2')")
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM explore_sessions").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM probation_verifications").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []
    finally:
        conn.close()

    # In-memory DB runs 0004 cleanly without writing any backup files.
    mem_conn = open_connection(Path(":memory:"))
    try:
        migs_0004_mem = _copy_migrations_up_to_0004(tmp_path / "migs_0004_mem")
        applied_mem = run_migrations(mem_conn, migrations_dir=migs_0004_mem)
        assert applied_mem == [
            "0001_initial.sql",
            "0002_core_tables.sql",
            "0003_llm_budget.sql",
            "0004_graduation_explorer.sql",
        ]
        assert _read_fk_pragma(mem_conn) == 1
        assert mem_conn.autocommit is False
    finally:
        mem_conn.close()


@pytest.mark.parametrize(
    "case_name,spec_json",
    [
        ("missing_spec_row", None),
        ("null_seed_url", '{"fetch_plan": {"seed_urls": []}}'),
        ("blank_seed_url", '{"fetch_plan": {"seed_urls": ["   "]}}'),
    ],
)
def test_migration_0004_fails_closed_when_seed_url_backfill_is_null(
    tmp_path: Path,
    case_name: str,
    spec_json: str | None,
) -> None:
    db_path = tmp_path / f"fail_closed_{case_name}.db"
    migs_0003 = _copy_migrations_up_to_0003(tmp_path / f"migs_{case_name}")

    conn = open_connection(db_path)
    try:
        run_migrations(conn, migrations_dir=migs_0003)
        conn.execute(
            """
            INSERT INTO sources (
                source_id, name, active_spec_version, graduation_state, health_state,
                created_at, updated_at
            ) VALUES ('src-bad', 'Broken Source', 1, 'scripted', 'healthy', ?, ?)
            """,
            (_TS, _TS),
        )
        if spec_json is not None:
            conn.execute(
                """
                INSERT INTO source_specs (source_id, version, spec_json, created_at)
                VALUES ('src-bad', 1, ?, ?)
                """,
                (spec_json, _TS),
            )
        conn.execute(
            """
            INSERT INTO records (source_id, record_key, data_json, status, first_seen, last_seen)
            VALUES ('src-bad', 'k1', '{}', 'active', ?, ?)
            """,
            (_TS, _TS),
        )
        conn.commit()

        with pytest.raises(sqlite3.IntegrityError):
            run_migrations(conn, migrations_dir=DEFAULT_MIGRATIONS_DIR)

        assert get_schema_version(conn) == "0003_llm_budget.sql"
        assert _read_fk_pragma(conn) == 1
        assert conn.autocommit is False
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []
        # Original table schema and child rows remain untouched.
        cols = {str(row[1]) for row in conn.execute("PRAGMA table_info(sources);").fetchall()}
        assert "seed_url" not in cols
        rec_row = conn.execute("SELECT COUNT(*) FROM records").fetchone()
        assert rec_row is not None and int(rec_row[0]) == 1
    finally:
        conn.close()


def test_migration_foreign_keys_off_rolls_back_on_fk_violation(tmp_path: Path) -> None:
    db_path = tmp_path / "fk_violation.db"
    mig_dir = _copy_migrations_up_to_0003(tmp_path / "migs_fk_violation")

    conn = open_connection(db_path)
    try:
        run_migrations(conn, migrations_dir=mig_dir)
        expected_counts = _populate_0003_database(conn)
        core_tables = (
            "sources",
            "source_specs",
            "snapshots",
            "records",
            "runs",
            "change_events",
        )

        # Synthetic foreign_keys_off migration that drops src-2, orphaning its child rows.
        (mig_dir / "0004_orphan_fk.sql").write_text(
            "-- faren:foreign_keys_off\nDELETE FROM sources WHERE source_id = 'src-2';\n",
            encoding="utf-8",
        )

        with pytest.raises(RuntimeError, match=r"foreign_key_check") as exc_info:
            run_migrations(conn, migrations_dir=mig_dir)
        assert "table=" in str(exc_info.value)
        assert "rowid=" in str(exc_info.value)

        assert get_schema_version(conn) == "0003_llm_budget.sql"
        assert _read_fk_pragma(conn) == 1
        assert conn.autocommit is False
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []
        assert _read_table_counts(conn, core_tables) == expected_counts
    finally:
        conn.close()


def test_migration_foreign_keys_off_rolls_back_on_base_exception(tmp_path: Path) -> None:
    rename_marker = "ALTER TABLE sources_new RENAME TO sources;"

    class _InterruptAfterDDLConnection(sqlite3.Connection):
        interrupt_armed: bool = False

        def executescript(self, sql_script: str) -> sqlite3.Cursor:
            if self.interrupt_armed:
                # Execute mid-script up through DROP TABLE sources + ALTER TABLE RENAME inside the
                # active transaction, then raise KeyboardInterrupt before runs rebuild or commit.
                assert rename_marker in sql_script
                prefix, _ = sql_script.split(rename_marker, 1)
                super().executescript(prefix + rename_marker)
                raise KeyboardInterrupt("simulated interrupt mid-migration")
            return super().executescript(sql_script)

    db_path = tmp_path / "base_exception.db"
    migs_0003 = _copy_migrations_up_to_0003(tmp_path / "migs_base_exc")

    conn = sqlite3.connect(db_path, autocommit=True, factory=_InterruptAfterDDLConnection)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.autocommit = False

        run_migrations(conn, migrations_dir=migs_0003)
        expected_counts = _populate_0003_database(conn)
        core_tables = (
            "sources",
            "source_specs",
            "snapshots",
            "records",
            "runs",
            "change_events",
        )

        conn.interrupt_armed = True
        with pytest.raises(KeyboardInterrupt, match="simulated interrupt"):
            run_migrations(conn, migrations_dir=DEFAULT_MIGRATIONS_DIR)

        assert get_schema_version(conn) == "0003_llm_budget.sql"
        assert _read_fk_pragma(conn) == 1
        assert conn.autocommit is False
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []
        assert _read_table_counts(conn, core_tables) == expected_counts
        cols = {str(row[1]) for row in conn.execute("PRAGMA table_info(sources);").fetchall()}
        assert "seed_url" not in cols
        tables = {
            str(row["name"])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert "sources_new" not in tables
        assert "explore_sessions" not in tables
        assert "probation_verifications" not in tables
    finally:
        conn.close()


def test_migration_foreign_keys_off_fails_closed_if_pragma_on_restore_not_observed(
    tmp_path: Path,
) -> None:
    class _BrokenRestoreFKConnection(sqlite3.Connection):
        block_fk_on: bool = False

        def execute(self, sql: str, parameters: object = ()) -> sqlite3.Cursor:
            if self.block_fk_on and sql.strip().upper().startswith("PRAGMA FOREIGN_KEYS=ON"):
                return super().execute("SELECT 1")
            return super().execute(sql, parameters)  # type: ignore[arg-type]

    db_path = tmp_path / "broken_restore_fk.db"
    migs_0003 = _copy_migrations_up_to_0003(tmp_path / "migs_broken_restore")

    conn = sqlite3.connect(db_path, autocommit=True, factory=_BrokenRestoreFKConnection)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.autocommit = False

        run_migrations(conn, migrations_dir=migs_0003)
        conn.block_fk_on = True

        with pytest.raises(RuntimeError, match="re-enable SQLite foreign_keys"):
            run_migrations(conn, migrations_dir=DEFAULT_MIGRATIONS_DIR)

        assert conn.autocommit is False
    finally:
        conn.close()


def test_migration_foreign_keys_off_fails_closed_if_pragma_off_not_observed(
    tmp_path: Path,
) -> None:
    class _StickyForeignKeysConnection(sqlite3.Connection):
        block_fk_off: bool = False
        ran_script: bool = False

        def execute(self, sql: str, parameters: object = ()) -> sqlite3.Cursor:
            if self.block_fk_off and sql.strip().upper().startswith("PRAGMA FOREIGN_KEYS=OFF"):
                # Simulate a connection where PRAGMA foreign_keys=OFF was silently ignored.
                return super().execute("SELECT 1")
            return super().execute(sql, parameters)  # type: ignore[arg-type]

        def executescript(self, sql_script: str) -> sqlite3.Cursor:
            if self.block_fk_off:
                self.ran_script = True
            return super().executescript(sql_script)

    db_path = tmp_path / "sticky_fk.db"
    migs_0003 = _copy_migrations_up_to_0003(tmp_path / "migs_sticky_fk")

    conn = sqlite3.connect(db_path, autocommit=True, factory=_StickyForeignKeysConnection)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.autocommit = False

        run_migrations(conn, migrations_dir=migs_0003)
        conn.block_fk_off = True

        with pytest.raises(RuntimeError, match="foreign_keys"):
            run_migrations(conn, migrations_dir=DEFAULT_MIGRATIONS_DIR)

        assert conn.ran_script is False
        assert get_schema_version(conn) == "0003_llm_budget.sql"
        assert _read_fk_pragma(conn) == 1
        assert conn.autocommit is False
    finally:
        conn.close()
