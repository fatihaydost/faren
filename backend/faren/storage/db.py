"""Single-writer async SQLite WAL database and idempotent SQL migration runner."""

from __future__ import annotations

import asyncio
import os
import re
import sqlite3
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from faren.time import format_sqlite_utc

DEFAULT_MIGRATIONS_DIR: Path = Path(__file__).resolve().parent / "migrations"
_FOREIGN_KEYS_OFF_DIRECTIVE = "-- faren:foreign_keys_off"
_SQL_TOKEN_RE = re.compile(
    r"""
    (?P<comment>--[^\n]*|/\*.*?\*/)
    |(?P<squote>'(?:''|[^'])*')
    |(?P<dquote>"(?:""|[^"])*")
    |(?P<bquote>`(?:``|[^`])*`)
    |(?P<bracket>\[[^\]]*\])
    |(?P<word>[A-Za-z_][A-Za-z0-9_]*)
    |(?P<dot>\.)
    |(?P<other>[^\s'"`\[\].A-Za-z_]+|[^\s])
    """,
    re.DOTALL | re.VERBOSE,
)
_LEADING_DIGITS_RE = re.compile(r"^(\d+)")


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


def _has_foreign_keys_off_directive(sql: str) -> bool:
    """Return True if leading migration header comments contain ``-- faren:foreign_keys_off``."""
    for line in sql.lstrip("\ufeff").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped == _FOREIGN_KEYS_OFF_DIRECTIVE:
            return True
        if stripped.startswith("--"):
            continue
        break
    return False


def _tokenize_sql(sql: str) -> list[tuple[str, str, str]]:
    """Tokenize SQL into non-comment ``(kind, raw, normalized_lower)`` tuples."""
    tokens: list[tuple[str, str, str]] = []
    for match in _SQL_TOKEN_RE.finditer(sql):
        kind = match.lastgroup
        if kind is None or kind == "comment":
            continue
        raw = match.group(0)
        if kind == "word":
            tokens.append(("word", raw, raw.lower()))
        elif kind == "squote":
            tokens.append(("squote", raw, raw[1:-1].replace("''", "'").lower()))
        elif kind == "dquote":
            tokens.append(("ident", raw, raw[1:-1].replace('""', '"').lower()))
        elif kind == "bquote":
            tokens.append(("ident", raw, raw[1:-1].replace("``", "`").lower()))
        elif kind == "bracket":
            tokens.append(("ident", raw, raw[1:-1].lower()))
        elif kind == "dot":
            tokens.append(("dot", raw, "."))
        else:
            tokens.append(("other", raw, raw))
    return tokens


def _validate_foreign_keys_off_sql(*, version: str, sql: str) -> None:
    """Reject transaction or foreign_keys PRAGMA statements inside foreign_keys_off migrations."""
    tokens = _tokenize_sql(sql)
    name_kinds = {"word", "ident", "squote"}
    for idx, (kind, _, value) in enumerate(tokens):
        if kind != "word":
            continue
        if value in {"begin", "commit", "rollback"}:
            raise ValueError(
                f"Migration {version} with {_FOREIGN_KEYS_OFF_DIRECTIVE} must not contain "
                f"transaction control statement {value.upper()!r}."
            )
        if (
            value == "end"
            and idx + 1 < len(tokens)
            and tokens[idx + 1][0] == "word"
            and tokens[idx + 1][2] == "transaction"
        ):
            raise ValueError(
                f"Migration {version} with {_FOREIGN_KEYS_OFF_DIRECTIVE} must not contain "
                "transaction control statement 'END TRANSACTION'."
            )
        if value == "pragma":
            target_idx = idx + 1
            if target_idx >= len(tokens):
                continue
            if (
                target_idx + 2 < len(tokens)
                and tokens[target_idx][0] in name_kinds
                and tokens[target_idx + 1][0] == "dot"
            ):
                target_idx += 2
            target_kind, _, target_val = tokens[target_idx]
            if target_kind in name_kinds and target_val == "foreign_keys":
                snippet = " ".join(tok[1] for tok in tokens[idx : target_idx + 1])
                raise ValueError(
                    f"Migration {version} with {_FOREIGN_KEYS_OFF_DIRECTIVE} must not contain "
                    f"{snippet!r}; foreign_keys state is managed by the migration runner."
                )


def _read_foreign_keys_pragma(conn: sqlite3.Connection) -> int:
    """Read back SQLite ``PRAGMA foreign_keys`` as an integer (0 or 1, or -1 if missing)."""
    row = conn.execute("PRAGMA foreign_keys;").fetchone()
    return int(row[0]) if row is not None else -1


def _fsync_directory(directory: Path) -> None:
    """Fsync a POSIX directory entry after atomic file replacement."""
    dir_fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _create_pre_migration_backup(conn: sqlite3.Connection, *, version: str) -> Path | None:
    """Write a WAL-consistent SQLite backup for on-disk DBs via ``sqlite3.Connection.backup()``.

    Returns the backup file path for on-disk databases, or ``None`` for ``:memory:``/temporary DBs.
    """
    main_file = ""
    for row in conn.execute("PRAGMA database_list;").fetchall():
        if str(row[1]) == "main":
            main_file = str(row[2])
            break
    if not main_file:
        return None

    db_file = Path(main_file)
    digit_match = _LEADING_DIGITS_RE.match(version)
    tag = digit_match.group(1) if digit_match is not None else Path(version).stem
    backup_path = db_file.parent / f"{db_file.name}.pre-{tag}.bak"

    tmp_fd, tmp_name = tempfile.mkstemp(
        dir=db_file.parent,
        prefix=f".{db_file.name}.pre-{tag}.",
        suffix=".tmp",
    )
    fd_closed = False
    try:
        os.close(tmp_fd)
        fd_closed = True
        tmp_path = Path(tmp_name)
        backup_conn = sqlite3.connect(tmp_path)
        try:
            conn.backup(backup_conn)
        finally:
            backup_conn.close()

        with tmp_path.open("r+b") as handle:
            os.fsync(handle.fileno())
        os.replace(tmp_path, backup_path)
        _fsync_directory(db_file.parent)
    except BaseException:
        if not fd_closed:
            os.close(tmp_fd)
        Path(tmp_name).unlink(missing_ok=True)
        raise

    return backup_path


def _apply_foreign_keys_off_migration(
    conn: sqlite3.Connection,
    *,
    version: str,
    sql: str,
    applied_at: str,
) -> None:
    """Apply a ``-- faren:foreign_keys_off`` migration with crash-safe C1 PRAGMA toggling."""
    _validate_foreign_keys_off_sql(version=version, sql=sql)

    # 1. Ensure no pending transaction before backup and PRAGMA toggle.
    conn.commit()
    # 2. Write WAL-consistent backup for on-disk DBs via sqlite3.Connection.backup().
    _create_pre_migration_backup(conn, version=version)
    conn.commit()

    try:
        # 3. Disable foreign_keys outside any transaction and verify via read-back (fail-closed).
        conn.autocommit = True
        conn.execute("PRAGMA foreign_keys=OFF;")
        fk_off = _read_foreign_keys_pragma(conn)
        if fk_off != 0:
            raise RuntimeError(
                f"Failed to disable SQLite foreign_keys before migration {version}: "
                f"PRAGMA foreign_keys returned {fk_off}."
            )

        # 4. Run migration DDL + schema_migrations insert + PRAGMA foreign_key_check atomically.
        conn.autocommit = False
        conn.executescript(sql)
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
            (version, applied_at),
        )
        fk_violations = conn.execute("PRAGMA foreign_key_check;").fetchall()
        if fk_violations:
            details = ", ".join(
                f"table={row[0]} rowid={row[1]} parent={row[2]} fkid={row[3]}"
                for row in fk_violations[:5]
            )
            raise RuntimeError(
                f"Migration {version} failed PRAGMA foreign_key_check "
                f"({len(fk_violations)} violation(s)): {details}"
            )

        # 5. Commit atomically.
        conn.commit()
    finally:
        # Unconditionally roll back FIRST so Exception OR BaseException cannot be committed by
        # toggling autocommit=True (safe no-op if commit already succeeded or autocommit is True).
        conn.rollback()
        try:
            conn.autocommit = True
            conn.execute("PRAGMA foreign_keys=ON;")
        finally:
            conn.autocommit = False
        fk_on = _read_foreign_keys_pragma(conn)
        if fk_on != 1:
            raise RuntimeError(
                f"Failed to re-enable SQLite foreign_keys after migration {version}: "
                f"PRAGMA foreign_keys returned {fk_on}."
            )


def _apply_single_migration(
    conn: sqlite3.Connection,
    *,
    version: str,
    sql: str,
    applied_at: str,
) -> None:
    """Apply one SQL migration script and record its version in a single atomic transaction."""
    if conn.autocommit is not False:
        raise RuntimeError("Migrations require a PEP 249 SQLite connection with autocommit=False.")
    if _has_foreign_keys_off_directive(sql):
        _apply_foreign_keys_off_migration(
            conn,
            version=version,
            sql=sql,
            applied_at=applied_at,
        )
        return
    # PEP 249 mode: a transaction is already active and executescript() does NOT pre-commit.
    try:
        conn.executescript(sql)
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
            (version, applied_at),
        )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def run_migrations(
    conn: sqlite3.Connection,
    migrations_dir: Path | None = None,
) -> list[str]:
    """Apply unapplied numbered ``*.sql`` migrations atomically in lexicographic order.

    Requires a PEP 249 SQLite connection with ``autocommit=False`` (as returned by
    ``open_connection()``). Returns the filenames of migrations applied during this call.
    """
    if conn.autocommit is not False:
        raise RuntimeError(
            "run_migrations requires a PEP 249 SQLite connection with autocommit=False."
        )
    target_dir = DEFAULT_MIGRATIONS_DIR if migrations_dir is None else migrations_dir
    if not target_dir.is_dir():
        raise FileNotFoundError(f"Migrations directory does not exist: {target_dir}")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL
        )
        """
    )
    conn.commit()

    applied_versions: set[str] = {
        str(row[0]) for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
    }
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
        applied_at = format_sqlite_utc(datetime.now(UTC))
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
            except BaseException:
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
