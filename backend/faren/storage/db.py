"""Single-writer async SQLite WAL database and idempotent SQL migration runner."""

from __future__ import annotations

import asyncio
import os
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_MIGRATIONS_DIR: Path = Path(__file__).resolve().parent / "migrations"


def resolve_default_db_path() -> Path:
    """Resolve the default SQLite database path independently of the working directory.

    Precedence:
    1. ``FAREN_DB_PATH`` environment variable (when set and non-empty), expanded with ``~``.
    2. ``$XDG_DATA_HOME/faren/faren.db`` when ``XDG_DATA_HOME`` expands to an absolute path.
    3. ``~/.local/share/faren/faren.db``.
    """
    env_db_path = os.environ.get("FAREN_DB_PATH", "").strip()
    if env_db_path:
        return Path(env_db_path).expanduser()

    xdg_data_home = os.environ.get("XDG_DATA_HOME", "").strip()
    if xdg_data_home:
        candidate_base = Path(xdg_data_home).expanduser()
        if candidate_base.is_absolute():
            return candidate_base / "faren" / "faren.db"

    return Path.home() / ".local" / "share" / "faren" / "faren.db"


def open_connection(db_path: Path) -> sqlite3.Connection:
    """Open a thread-checked SQLite connection configured for WAL mode and foreign keys.

    Uses Python 3.12 PEP 249 transaction control (``autocommit=False``) after applying
    connection-level PRAGMAs, avoiding legacy ``isolation_level`` locale-sensitive DML parsing
    quirks (such as uppercase ``INSERT`` under ``tr_TR.UTF-8``) and implicit commits in
    ``executescript()``.
    """
    resolved_path = db_path.expanduser()
    if str(resolved_path) != ":memory:":
        resolved_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(resolved_path, autocommit=True)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.autocommit = False
    except Exception:
        conn.close()
        raise
    return conn


def get_journal_mode(conn: sqlite3.Connection) -> str:
    """Return the active SQLite journal mode in lowercase (e.g., ``'wal'``)."""
    row = conn.execute("PRAGMA journal_mode;").fetchone()
    return str(row[0]).lower() if row is not None else ""


def get_schema_version(conn: sqlite3.Connection) -> str | None:
    """Return the highest applied migration filename, or ``None`` if none are applied."""
    table_row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
    ).fetchone()
    if table_row is None:
        return None

    row = conn.execute(
        "SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1"
    ).fetchone()
    return str(row[0]) if row is not None else None


def _apply_single_migration(
    conn: sqlite3.Connection,
    *,
    version: str,
    sql: str,
    applied_at: str,
) -> None:
    """Apply one SQL migration script and record its version in a single atomic transaction."""
    if conn.autocommit is False:
        # PEP 249 mode: a transaction is already active and executescript() does NOT pre-commit.
        try:
            conn.executescript(sql)
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (version, applied_at),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        return

    if conn.autocommit is True:
        try:
            conn.executescript(f"BEGIN IMMEDIATE;\n{sql}\n")
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (version, applied_at),
            )
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        return

    # Legacy sqlite3 transaction control (sqlite3.LEGACY_TRANSACTION_CONTROL):
    # executescript() commits any prior transaction and runs in autocommit unless BEGIN is inside.
    try:
        conn.executescript(f"BEGIN IMMEDIATE;\n{sql}\n")
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
            (version, applied_at),
        )
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise


def run_migrations(
    conn: sqlite3.Connection,
    migrations_dir: Path | None = None,
) -> list[str]:
    """Apply unapplied numbered ``*.sql`` migrations atomically in lexicographic order.

    Returns the filenames of migrations applied during this call.
    """
    target_dir = DEFAULT_MIGRATIONS_DIR if migrations_dir is None else migrations_dir
    if not target_dir.is_dir():
        raise FileNotFoundError(f"Migrations directory does not exist: {target_dir}")
    if conn.autocommit is not False and conn.in_transaction:
        raise RuntimeError("run_migrations cannot be called inside an active transaction.")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL
        )
        """
    )
    if conn.autocommit is not True:
        conn.commit()

    applied_versions: set[str] = {
        str(row[0]) for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
    }
    if conn.autocommit is False:
        # Release the read snapshot before executing pending migrations.
        conn.commit()

    migration_files = sorted(
        (path for path in target_dir.iterdir() if path.is_file() and path.suffix == ".sql"),
        key=lambda path: path.name,
    )

    newly_applied: list[str] = []
    for migration_file in migration_files:
        version = migration_file.name
        if version in applied_versions:
            continue

        sql = migration_file.read_text(encoding="utf-8")
        applied_at = datetime.now(UTC).isoformat()
        _apply_single_migration(conn, version=version, sql=sql, applied_at=applied_at)

        applied_versions.add(version)
        newly_applied.append(version)

    return newly_applied


class Database:
    """Async wrapper owning a single SQLite writer connection on a dedicated worker thread."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._executor: ThreadPoolExecutor | None = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="faren-sqlite",
        )
        self._conn: sqlite3.Connection | None = None
        self._worker_used = False
        self._closed = False

    @property
    def db_path(self) -> Path:
        """Path to the backing SQLite database file."""
        return self._db_path

    async def initialize(self, migrations_dir: Path | None = None) -> list[str]:
        """Open the SQLite connection on the worker thread and apply pending migrations."""
        executor = self._require_executor()

        def _init_on_worker() -> list[str]:
            created_here = self._conn is None
            conn = self._conn if self._conn is not None else open_connection(self._db_path)
            try:
                applied = run_migrations(conn, migrations_dir=migrations_dir)
            except Exception:
                if created_here:
                    conn.close()
                raise
            self._conn = conn
            return applied

        self._worker_used = True
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(executor, _init_on_worker)

    async def run[T](self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """Execute a synchronous callback against the SQLite connection on the worker thread."""
        executor = self._require_executor()

        def _execute_on_worker() -> T:
            if self._conn is None:
                raise RuntimeError("Database is not initialized; call await db.initialize() first.")
            with self._conn:
                return fn(self._conn)

        self._worker_used = True
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(executor, _execute_on_worker)

    async def journal_mode(self) -> str:
        """Return the active SQLite journal mode."""
        return await self.run(get_journal_mode)

    async def schema_version(self) -> str | None:
        """Return the latest applied migration filename, or ``None`` if none are applied."""
        return await self.run(get_schema_version)

    async def close(self) -> None:
        """Close the SQLite connection on its owning thread and shut down the worker executor."""
        if self._closed or self._executor is None:
            return

        self._closed = True
        executor = self._executor
        self._executor = None

        def _close_on_worker() -> None:
            if self._conn is not None:
                conn = self._conn
                self._conn = None
                conn.close()

        try:
            if self._worker_used:
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(executor, _close_on_worker)
        finally:
            executor.shutdown(wait=True)

    def _require_executor(self) -> ThreadPoolExecutor:
        if self._closed or self._executor is None:
            raise RuntimeError("Database is closed.")
        return self._executor


__all__ = [
    "DEFAULT_MIGRATIONS_DIR",
    "Database",
    "get_journal_mode",
    "get_schema_version",
    "open_connection",
    "resolve_default_db_path",
    "run_migrations",
]
