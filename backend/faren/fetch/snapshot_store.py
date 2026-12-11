"""Immutable relative-path snapshot disk store, confined SnapshotReader factory, and retention."""

from __future__ import annotations

import errno
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import threading
from collections.abc import Iterator, Sequence
from collections.abc import Set as AbstractSet
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from faren.fetch.http_fetcher import FetchedDocument, FetchedXHR
from faren.ids import new_ulid
from faren.sandbox.base import SnapshotReader
from faren.sources.models import (
    CapturedXHR,
    SnapshotBundle,
    SnapshotDoc,
    validate_relative_snapshot_path,
)
from faren.storage.repositories import SnapshotRepository, SnapshotRow, SourceRepository
from faren.time import validate_utc_datetime

DEFAULT_RETENTION_DAYS: int = 30
DEFAULT_MIN_KEEP_SNAPSHOTS: int = 50
MAX_CAPTURED_XHR_PER_DOC: int = 16
MAX_CAPTURED_XHR_ITEM_BYTES: int = 1_048_576
MAX_CAPTURED_XHR_TOTAL_BYTES: int = 4_194_304
SAFE_SEGMENT_PATTERN: str = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$"

_SAFE_SEGMENT_RE: re.Pattern[str] = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", re.ASCII)


def _validate_safe_segment(value: str, field_name: str) -> str:
    """Validate that an ID segment strictly matches SAFE_SEGMENT_PATTERN."""
    if not isinstance(value, str) or _SAFE_SEGMENT_RE.fullmatch(value) is None:
        raise ValueError(
            f"{field_name} {value!r} must match {SAFE_SEGMENT_PATTERN} "
            "(path traversal and special characters are forbidden)"
        )
    return value


def _validate_non_negative_int(value: int, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field_name} must be a non-negative integer, got {value!r}")
    return value


def _atomic_write_bytes(target_path: Path, data: bytes) -> None:
    """Write ``data`` into ``target_path`` atomically via a sibling temp file + ``os.replace``."""
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target_path.parent,
            prefix=f".{target_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            tmp_file.write(data)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, target_path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def _read_confined_bytes(path: Path) -> bytes:
    """Read raw bytes from a regular non-symlink file without following symlinks."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(
                f"Symlink traversal is forbidden for snapshot file: {path.name!r}"
            ) from exc
        raise

    try:
        file_stat = os.fstat(fd)
        if stat.S_ISDIR(file_stat.st_mode):
            raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), str(path))
        if not stat.S_ISREG(file_stat.st_mode):
            raise ValueError(f"Snapshot path {path.name!r} is not a regular file")
    except BaseException:
        os.close(fd)
        raise

    with os.fdopen(fd, "rb") as handle:
        return handle.read()


@dataclass(frozen=True, slots=True)
class SnapshotMeta:
    """Lightweight immutable snapshot metadata used for pure retention decisions."""

    bundle_id: str
    fetched_at: datetime
    pinned: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.bundle_id, str) or not self.bundle_id.strip():
            raise ValueError("bundle_id must be a non-blank string")
        if not isinstance(self.pinned, bool):
            raise TypeError(f"pinned must be a bool, got {type(self.pinned).__name__}")
        object.__setattr__(self, "fetched_at", validate_utc_datetime(self.fetched_at))


def select_snapshots_to_prune(
    snapshots: Sequence[SnapshotMeta],
    *,
    now: datetime,
    protected_bundle_ids: AbstractSet[str] = frozenset(),
    max_age_days: int = DEFAULT_RETENTION_DAYS,
    min_keep_count: int = DEFAULT_MIN_KEEP_SNAPSHOTS,
) -> list[SnapshotMeta]:
    """Select snapshots eligible for pruning under max(age, latest-N) + pin protection.

    A snapshot is retained if ANY of the following holds:
    - It ranks within the newest ``min_keep_count`` snapshots ordered by
      ``(fetched_at, bundle_id)`` descending.
    - Its ``fetched_at`` is within ``max_age_days`` days of ``now`` (inclusive).
    - Its ``pinned`` flag is ``True``.
    - Its ``bundle_id`` is present in ``protected_bundle_ids`` (e.g. ``last_healthy_bundle_id``).

    Returns prunable ``SnapshotMeta`` entries in deterministic ``(fetched_at, bundle_id)``
    descending order.
    """
    now_utc = validate_utc_datetime(now)
    _validate_non_negative_int(max_age_days, "max_age_days")
    _validate_non_negative_int(min_keep_count, "min_keep_count")

    cutoff = now_utc - timedelta(days=max_age_days)
    ordered = sorted(
        snapshots,
        key=lambda item: (item.fetched_at, item.bundle_id),
        reverse=True,
    )

    to_prune: list[SnapshotMeta] = []
    for idx, item in enumerate(ordered):
        if (
            idx < min_keep_count
            or item.fetched_at >= cutoff
            or item.pinned
            or item.bundle_id in protected_bundle_ids
        ):
            continue
        to_prune.append(item)
    return to_prune


class SnapshotStore:
    """Immutable on-disk snapshot bundle store with strict relative-path confinement."""

    def __init__(self, base_dir: Path) -> None:
        self._base_dir: Path = base_dir.expanduser().resolve()
        self._ephemeral_pins_lock: threading.Lock = threading.Lock()
        self._ephemeral_pins: dict[str, int] = {}

    def add_ephemeral_pin(self, bundle_id: str) -> None:
        """Increment the thread-safe in-memory pin refcount for ``bundle_id`` (D3, n9)."""
        safe_bundle = _validate_safe_segment(bundle_id, "bundle_id")
        with self._ephemeral_pins_lock:
            self._ephemeral_pins[safe_bundle] = self._ephemeral_pins.get(safe_bundle, 0) + 1

    def remove_ephemeral_pin(self, bundle_id: str) -> None:
        """Decrement the thread-safe in-memory pin refcount for ``bundle_id`` (safe no-op at 0)."""
        safe_bundle = _validate_safe_segment(bundle_id, "bundle_id")
        with self._ephemeral_pins_lock:
            current = self._ephemeral_pins.get(safe_bundle, 0)
            if current <= 1:
                self._ephemeral_pins.pop(safe_bundle, None)
            else:
                self._ephemeral_pins[safe_bundle] = current - 1

    def ephemeral_pinned_bundle_ids(self) -> frozenset[str]:
        """Return an immutable snapshot of all bundle IDs currently pinned in memory."""
        with self._ephemeral_pins_lock:
            return frozenset(self._ephemeral_pins.keys())

    @contextmanager
    def pin_bundle(self, bundle_id: str) -> Iterator[None]:
        """Context manager pinning ``bundle_id`` in memory against DB and disk pruning."""
        self.add_ephemeral_pin(bundle_id)
        try:
            yield
        finally:
            self.remove_ephemeral_pin(bundle_id)

    @property
    def base_dir(self) -> Path:
        """Canonical resolved root directory for persisted snapshot bundles."""
        return self._base_dir

    def _source_dir(self, source_id: str) -> Path:
        safe_source = _validate_safe_segment(source_id, "source_id")
        base_root = self._base_dir.resolve()
        candidate = base_root / safe_source
        if candidate.is_symlink():
            raise ValueError(f"Symlink source directory is forbidden: {safe_source!r}")
        resolved = candidate.resolve()
        if resolved == base_root or not resolved.is_relative_to(base_root):
            raise ValueError(f"Resolved source directory escapes snapshot root: {safe_source!r}")
        return resolved

    def _bundle_dir(self, source_id: str, bundle_id: str) -> Path:
        safe_source = _validate_safe_segment(source_id, "source_id")
        safe_bundle = _validate_safe_segment(bundle_id, "bundle_id")
        base_root = self._base_dir.resolve()
        source_dir = self._source_dir(safe_source)
        candidate = source_dir / safe_bundle
        if candidate.is_symlink():
            raise ValueError(f"Symlink bundle directory is forbidden: {safe_bundle!r}")
        resolved = candidate.resolve()
        if (
            resolved == source_dir
            or not resolved.is_relative_to(source_dir)
            or not resolved.is_relative_to(base_root)
        ):
            raise ValueError(f"Resolved bundle directory escapes source root: {safe_bundle!r}")
        return resolved

    def _resolve_confined_file(self, bundle_dir: Path, rel_path: str) -> Path:
        normalized = validate_relative_snapshot_path(rel_path)
        bundle_root = bundle_dir.resolve()
        current = bundle_root
        for part in normalized.split("/"):
            current = current / part
            if current.is_symlink():
                raise ValueError(
                    f"Symlink component {part!r} in snapshot path {rel_path!r} is forbidden"
                )
        resolved = current.resolve()
        if resolved == bundle_root or not resolved.is_relative_to(bundle_root):
            raise ValueError(f"Resolved snapshot path {rel_path!r} escapes bundle root")
        return resolved

    def save_bundle(
        self,
        source_id: str,
        documents: Sequence[FetchedDocument],
        *,
        fetched_at: datetime,
        bundle_id: str | None = None,
    ) -> SnapshotBundle:
        """Persist ``documents`` atomically as ``doc_000.bin``.. and return a ``SnapshotBundle``."""
        safe_source = _validate_safe_segment(source_id, "source_id")
        safe_bundle = (
            new_ulid() if bundle_id is None else _validate_safe_segment(bundle_id, "bundle_id")
        )
        fetched_at_utc = validate_utc_datetime(fetched_at)
        if not documents:
            raise ValueError("documents must contain at least one FetchedDocument")

        snapshot_docs: list[SnapshotDoc] = []
        raw_payloads: list[tuple[str, bytes]] = []
        for idx, doc in enumerate(documents):
            if not isinstance(doc, FetchedDocument):
                raise TypeError(
                    f"Expected FetchedDocument at index {idx}, got {type(doc).__name__}"
                )
            if len(doc.captured_xhr) > MAX_CAPTURED_XHR_PER_DOC:
                raise ValueError(
                    f"Document {idx} has {len(doc.captured_xhr)} captured_xhr entries, "
                    f"exceeding cap ({MAX_CAPTURED_XHR_PER_DOC})"
                )

            saved_xhrs: list[CapturedXHR] = []
            total_xhr_bytes = 0
            for xhr_idx, xhr in enumerate(doc.captured_xhr):
                if not isinstance(xhr, FetchedXHR):
                    raise TypeError(
                        f"Expected FetchedXHR at doc {idx} captured_xhr[{xhr_idx}], "
                        f"got {type(xhr).__name__}"
                    )
                item_size = len(xhr.raw_bytes)
                if item_size > MAX_CAPTURED_XHR_ITEM_BYTES:
                    raise ValueError(
                        f"Document {idx} captured_xhr[{xhr_idx}] size ({item_size} bytes) "
                        f"exceeds per-item byte cap ({MAX_CAPTURED_XHR_ITEM_BYTES})"
                    )
                total_xhr_bytes += item_size
                if total_xhr_bytes > MAX_CAPTURED_XHR_TOTAL_BYTES:
                    raise ValueError(
                        f"Document {idx} total captured_xhr size ({total_xhr_bytes} bytes) "
                        f"exceeds per-document total cap ({MAX_CAPTURED_XHR_TOTAL_BYTES})"
                    )
                xhr_rel_path = f"doc_{idx:03d}_xhr_{xhr_idx:03d}.bin"
                saved_xhrs.append(
                    CapturedXHR(
                        url=xhr.url,
                        method=xhr.method,
                        status_code=xhr.status_code,
                        content_type=xhr.content_type,
                        body_sha256=xhr.body_sha256,
                        raw_bytes_path=xhr_rel_path,
                    )
                )
                raw_payloads.append((xhr_rel_path, xhr.raw_bytes))

            rel_path = f"doc_{idx:03d}.bin"
            snapshot_docs.append(
                SnapshotDoc(
                    url=doc.url,
                    content_type=doc.content_type,
                    status_code=doc.status_code,
                    sha256=doc.sha256,
                    raw_bytes_path=rel_path,
                    captured_xhr=saved_xhrs,
                )
            )
            raw_payloads.append((rel_path, doc.raw_bytes))

        # Validate the entire SnapshotBundle contract before touching the filesystem.
        bundle = SnapshotBundle(
            bundle_id=safe_bundle,
            source_id=safe_source,
            fetched_at=fetched_at_utc,
            documents=snapshot_docs,
        )

        source_dir = self._source_dir(safe_source)
        bundle_dir = self._bundle_dir(safe_source, safe_bundle)
        if source_dir.exists() and not source_dir.is_dir():
            raise ValueError(f"Snapshot source path {source_dir} exists and is not a directory")

        source_dir.mkdir(parents=True, exist_ok=True)
        bundle_dir.mkdir(parents=False, exist_ok=False)
        try:
            for rel_path, raw_bytes in raw_payloads:
                target_path = self._resolve_confined_file(bundle_dir, rel_path)
                _atomic_write_bytes(target_path, raw_bytes)
        except BaseException:
            shutil.rmtree(bundle_dir, ignore_errors=True)
            raise

        return bundle

    def stage_ephemeral_bundle(
        self,
        source_id: str,
        documents: Sequence[FetchedDocument],
        *,
        fetched_at: datetime,
        bundle_id: str | None = None,
    ) -> SnapshotBundle:
        """Write an ephemeral disk-only bundle without creating any SQLite ``snapshots`` row (C7).

        Intended for Repairer shadow re-fetches and Explorer pre-approval previews. Callers MUST
        hold ``pin_bundle(bundle.bundle_id)`` while the bundle is in use and unlink disk files via
        ``delete_bundle_files`` if the candidate is rejected, cancelled, or not committed.
        """
        return self.save_bundle(
            source_id,
            documents,
            fetched_at=fetched_at,
            bundle_id=bundle_id,
        )

    def open_reader(self, bundle: SnapshotBundle) -> SnapshotReader:
        """Create a read-only ``SnapshotReader`` strictly confined to ``bundle``'s directory."""
        if not isinstance(bundle, SnapshotBundle):
            raise TypeError(f"Expected SnapshotBundle, got {type(bundle).__name__}")

        safe_source = _validate_safe_segment(bundle.source_id, "source_id")
        safe_bundle = _validate_safe_segment(bundle.bundle_id, "bundle_id")
        # Validate confinement and symlink safety upfront before returning the reader.
        self._bundle_dir(safe_source, safe_bundle)

        def _load_bytes(rel_path: str) -> bytes:
            current_bundle_dir = self._bundle_dir(safe_source, safe_bundle)
            target_path = self._resolve_confined_file(current_bundle_dir, rel_path)
            return _read_confined_bytes(target_path)

        return SnapshotReader(bundle=bundle, bytes_loader=_load_bytes)

    def delete_bundle_files(self, source_id: str, bundle_id: str) -> None:
        """Delete a confined bundle directory on disk; no-op if already absent."""
        bundle_dir = self._bundle_dir(source_id, bundle_id)
        if not bundle_dir.exists():
            return
        if not bundle_dir.is_dir():
            raise ValueError(f"Snapshot bundle path {bundle_dir} is not a directory")
        shutil.rmtree(bundle_dir)

    def prune_source_db(
        self,
        conn: sqlite3.Connection,
        source_id: str,
        *,
        now: datetime,
        protected_bundle_ids: AbstractSet[str] = frozenset(),
        max_age_days: int = DEFAULT_RETENTION_DAYS,
        min_keep_count: int = DEFAULT_MIN_KEEP_SNAPSHOTS,
    ) -> list[str]:
        """Delete expired snapshot rows in SQLite only (never unlinks files on disk).

        Executes inside the caller-owned SQLite transaction (never commits or rolls back).
        Always protects ``source.last_healthy_bundle_id`` in addition to ``pinned`` rows and
        caller-supplied ``protected_bundle_ids``.

        Returns the list of pruned ``bundle_id`` values whose files may be unlinked strictly
        AFTER the owning SQLite transaction commits.
        """
        safe_source = _validate_safe_segment(source_id, "source_id")
        now_utc = validate_utc_datetime(now)
        _validate_non_negative_int(max_age_days, "max_age_days")
        _validate_non_negative_int(min_keep_count, "min_keep_count")

        rows: list[SnapshotRow] = SnapshotRepository.list_for_source(conn, safe_source)
        source_row = SourceRepository.get(conn, safe_source)

        effective_protected: set[str] = set(protected_bundle_ids)
        effective_protected.update(self.ephemeral_pinned_bundle_ids())
        if source_row is not None and source_row.last_healthy_bundle_id is not None:
            effective_protected.add(source_row.last_healthy_bundle_id)

        metas = [
            SnapshotMeta(
                bundle_id=row.bundle_id,
                fetched_at=row.fetched_at,
                pinned=row.pinned,
            )
            for row in rows
        ]
        to_prune = select_snapshots_to_prune(
            metas,
            now=now_utc,
            protected_bundle_ids=effective_protected,
            max_age_days=max_age_days,
            min_keep_count=min_keep_count,
        )
        pruned_db_bundle_ids = [
            _validate_safe_segment(item.bundle_id, "bundle_id") for item in to_prune
        ]

        if pruned_db_bundle_ids:
            SnapshotRepository.delete_many(conn, pruned_db_bundle_ids)

        return pruned_db_bundle_ids

    def cleanup_pruned_and_orphan_files(
        self,
        source_id: str,
        pruned_bundle_ids: Sequence[str],
        remaining_bundle_ids: AbstractSet[str],
    ) -> list[str]:
        """Delete pruned bundle directories and sweep untracked orphan directories on disk.

        Intended to run strictly AFTER the owning ``prune_source_db`` SQLite transaction commits
        so a rolled-back DB transaction never leaves dangling snapshot rows pointing to deleted
        files. Returns ``swept_orphan_dir_ids``.
        """
        safe_source = _validate_safe_segment(source_id, "source_id")
        source_dir = self._source_dir(safe_source)
        ephemeral_pins = self.ephemeral_pinned_bundle_ids()
        effective_remaining = set(remaining_bundle_ids) | ephemeral_pins
        effective_pruned = [bid for bid in pruned_bundle_ids if bid not in ephemeral_pins]

        for bundle_id in effective_pruned:
            self._bundle_dir(safe_source, bundle_id)

        for bundle_id in effective_pruned:
            self.delete_bundle_files(safe_source, bundle_id)

        swept_orphan_dir_ids: list[str] = []
        if source_dir.exists():
            if not source_dir.is_dir():
                raise ValueError(
                    f"Expected directory for source snapshots at {source_dir}, found non-directory"
                )
            source_root = source_dir.resolve()
            for entry in sorted(source_dir.iterdir(), key=lambda path: path.name):
                if entry.is_symlink() or not entry.is_dir():
                    continue
                if entry.name in effective_remaining:
                    continue
                resolved_entry = entry.resolve()
                if resolved_entry == source_root or not resolved_entry.is_relative_to(source_root):
                    continue
                shutil.rmtree(resolved_entry)
                swept_orphan_dir_ids.append(entry.name)

        return swept_orphan_dir_ids

    def prune_source(
        self,
        conn: sqlite3.Connection,
        source_id: str,
        *,
        now: datetime,
        protected_bundle_ids: AbstractSet[str] = frozenset(),
        max_age_days: int = DEFAULT_RETENTION_DAYS,
        min_keep_count: int = DEFAULT_MIN_KEEP_SNAPSHOTS,
    ) -> tuple[list[str], list[str]]:
        """Prune expired snapshots in DB + disk and sweep orphan bundle directories.

        Executes inside the caller-owned SQLite transaction (never commits or rolls back).
        Always protects ``source.last_healthy_bundle_id`` in addition to ``pinned`` rows and
        caller-supplied ``protected_bundle_ids``.

        Returns ``(pruned_db_bundle_ids, swept_orphan_dir_ids)``.
        """
        safe_source = _validate_safe_segment(source_id, "source_id")
        self._source_dir(safe_source)

        pruned_db_bundle_ids = self.prune_source_db(
            conn,
            safe_source,
            now=now,
            protected_bundle_ids=protected_bundle_ids,
            max_age_days=max_age_days,
            min_keep_count=min_keep_count,
        )

        remaining_rows = SnapshotRepository.list_for_source(conn, safe_source)
        source_row = SourceRepository.get(conn, safe_source)
        keep_on_disk_ids: set[str] = {row.bundle_id for row in remaining_rows}
        keep_on_disk_ids.update(protected_bundle_ids)
        keep_on_disk_ids.update(self.ephemeral_pinned_bundle_ids())
        if source_row is not None and source_row.last_healthy_bundle_id is not None:
            keep_on_disk_ids.add(source_row.last_healthy_bundle_id)

        swept_orphan_dir_ids = self.cleanup_pruned_and_orphan_files(
            safe_source,
            pruned_db_bundle_ids,
            keep_on_disk_ids,
        )
        return pruned_db_bundle_ids, swept_orphan_dir_ids


__all__ = [
    "DEFAULT_MIN_KEEP_SNAPSHOTS",
    "DEFAULT_RETENTION_DAYS",
    "MAX_CAPTURED_XHR_ITEM_BYTES",
    "MAX_CAPTURED_XHR_PER_DOC",
    "MAX_CAPTURED_XHR_TOTAL_BYTES",
    "SAFE_SEGMENT_PATTERN",
    "SnapshotMeta",
    "SnapshotStore",
    "select_snapshots_to_prune",
]
