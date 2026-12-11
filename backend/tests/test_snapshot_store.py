"""Unit and SQLite integration tests for SnapshotStore, retention, and orphan sweep."""

from __future__ import annotations

import ast
import hashlib
import os
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from faren.fetch import (
    DEFAULT_MIN_KEEP_SNAPSHOTS,
    DEFAULT_RETENTION_DAYS,
    FetchedDocument,
    SnapshotMeta,
    SnapshotStore,
    select_snapshots_to_prune,
)
from faren.fetch.snapshot_store import (
    DEFAULT_MIN_KEEP_SNAPSHOTS as ModuleDefaultMinKeep,
)
from faren.fetch.snapshot_store import (
    DEFAULT_RETENTION_DAYS as ModuleDefaultRetentionDays,
)
from faren.fetch.snapshot_store import (
    SnapshotMeta as ModuleSnapshotMeta,
)
from faren.fetch.snapshot_store import (
    SnapshotStore as ModuleSnapshotStore,
)
from faren.fetch.snapshot_store import (
    select_snapshots_to_prune as module_select_snapshots_to_prune,
)
from faren.ids import is_valid_ulid
from faren.sources.models import SnapshotBundle, SnapshotDoc
from faren.storage.db import open_connection, run_migrations
from faren.storage.repositories import SnapshotRepository, SourceRepository, SourceRow

_NOW = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)


def _make_fetched_doc(
    payload: bytes = b"<html><body>hello</body></html>",
    *,
    url: str = "https://example.org/announcements",
    status_code: int = 200,
    content_type: str = "text/html; charset=utf-8",
    sha256: str | None = None,
) -> FetchedDocument:
    return FetchedDocument(
        url=url,
        status_code=status_code,
        content_type=content_type,
        raw_bytes=payload,
        sha256=sha256 if sha256 is not None else hashlib.sha256(payload).hexdigest(),
    )


def _make_source_row(
    source_id: str,
    *,
    last_healthy_bundle_id: str | None = None,
    created_at: datetime = _NOW - timedelta(days=60),
) -> SourceRow:
    return SourceRow(
        source_id=source_id,
        name=f"Source {source_id}",
        seed_url="https://example.org/announcements",
        active_spec_version=1,
        last_healthy_bundle_id=last_healthy_bundle_id,
        created_at=created_at,
        updated_at=created_at,
    )


def _build_metas(
    count: int,
    *,
    age_days: int,
    pinned_indices: set[int] | None = None,
) -> list[SnapshotMeta]:
    """Build ``count`` SnapshotMeta items ordered oldest (index 0) to newest (index count-1)."""
    pinned_set = pinned_indices or set()
    base = _NOW - timedelta(days=age_days)
    return [
        SnapshotMeta(
            bundle_id=f"bundle_{idx:03d}",
            fetched_at=base + timedelta(seconds=idx),
            pinned=idx in pinned_set,
        )
        for idx in range(count)
    ]


def test_retention_keeps_whichever_retains_more_and_protects_pinned_and_last_healthy() -> None:
    """Retention keeps max(30d, latest 50) plus pinned and protected_bundle_ids."""
    assert DEFAULT_RETENTION_DAYS == 30
    assert DEFAULT_MIN_KEEP_SNAPSHOTS == 50

    # 1. 60 unpinned snapshots 1 day old -> prune [] (within 30 days keeps all 60)
    recent_60 = _build_metas(60, age_days=1)
    assert select_snapshots_to_prune(recent_60, now=_NOW) == []

    # 2. 60 unpinned snapshots 40 days old -> prune oldest 10 (keep latest 50)
    old_60 = _build_metas(60, age_days=40)
    pruned_old_60 = select_snapshots_to_prune(old_60, now=_NOW)
    assert len(pruned_old_60) == 10
    assert {item.bundle_id for item in pruned_old_60} == {f"bundle_{i:03d}" for i in range(10)}
    # Deterministic descending (fetched_at, bundle_id) ordering
    assert [item.bundle_id for item in pruned_old_60] == [
        f"bundle_{i:03d}" for i in range(9, -1, -1)
    ]

    # 3. 10 unpinned snapshots 40 days old -> prune [] (min_keep_count=50 retains all 10)
    old_10 = _build_metas(10, age_days=40)
    assert select_snapshots_to_prune(old_10, now=_NOW) == []

    # 4. 60 snapshots 40 days old with 1 pinned + 1 in protected_bundle_ids (last healthy)
    #    in the oldest 10 -> prune 8, keep both (Review Focus #5)
    old_60_protected = _build_metas(60, age_days=40, pinned_indices={2})
    last_healthy_id = "bundle_005"
    pruned_8 = select_snapshots_to_prune(
        old_60_protected,
        now=_NOW,
        protected_bundle_ids={last_healthy_id},
    )
    pruned_ids = {item.bundle_id for item in pruned_8}
    assert len(pruned_8) == 8
    assert "bundle_002" not in pruned_ids
    assert last_healthy_id not in pruned_ids
    assert pruned_ids == {f"bundle_{i:03d}" for i in range(10)} - {"bundle_002", last_healthy_id}

    # 4b. When pinned/protected are already inside the latest 50, oldest 10 are still pruned
    old_60_recent_protected = _build_metas(60, age_days=40, pinned_indices={59})
    pruned_10 = select_snapshots_to_prune(
        old_60_recent_protected,
        now=_NOW,
        protected_bundle_ids={"bundle_058"},
    )
    assert len(pruned_10) == 10
    assert {item.bundle_id for item in pruned_10} == {f"bundle_{i:03d}" for i in range(10)}

    # 4c. Empty input returns []
    assert select_snapshots_to_prune([], now=_NOW) == []

    # 5. Exact 30-day cutoff boundary: age == 30d kept, age == 30d + 1us pruned outside min_keep
    cutoff = _NOW - timedelta(days=30)
    boundary_snaps = [
        SnapshotMeta(bundle_id="b_newest", fetched_at=_NOW - timedelta(hours=1), pinned=False),
        SnapshotMeta(bundle_id="b_exact_30d", fetched_at=cutoff, pinned=False),
        SnapshotMeta(
            bundle_id="b_just_over_30d",
            fetched_at=cutoff - timedelta(microseconds=1),
            pinned=False,
        ),
    ]
    pruned_boundary = select_snapshots_to_prune(
        boundary_snaps,
        now=_NOW,
        max_age_days=30,
        min_keep_count=1,
    )
    assert [item.bundle_id for item in pruned_boundary] == ["b_just_over_30d"]

    # 6. Tie-breaking on identical fetched_at is deterministic by bundle_id descending
    tied_ts = _NOW - timedelta(days=45)
    tied_snaps = [
        SnapshotMeta(bundle_id="b_a", fetched_at=tied_ts, pinned=False),
        SnapshotMeta(bundle_id="b_c", fetched_at=tied_ts, pinned=False),
        SnapshotMeta(bundle_id="b_b", fetched_at=tied_ts, pinned=False),
    ]
    pruned_tied = select_snapshots_to_prune(tied_snaps, now=_NOW, min_keep_count=2)
    assert [item.bundle_id for item in pruned_tied] == ["b_a"]

    # 7. Timezone-aware non-UTC now & fetched_at normalize to UTC accurately
    tz_plus_3 = timezone(timedelta(hours=3))
    now_plus_3 = _NOW.astimezone(tz_plus_3)
    meta_plus_3 = SnapshotMeta(
        bundle_id="b_tz",
        fetched_at=(_NOW - timedelta(days=30)).astimezone(tz_plus_3),
        pinned=False,
    )
    assert meta_plus_3.fetched_at.tzinfo == UTC
    assert select_snapshots_to_prune([meta_plus_3], now=now_plus_3, min_keep_count=0) == []

    # 8. Validation errors: naive datetimes and invalid retention bounds
    with pytest.raises(ValueError, match="naive"):
        select_snapshots_to_prune(old_10, now=datetime(2026, 6, 15, 12, 0, 0))
    with pytest.raises(ValueError, match="naive"):
        SnapshotMeta(bundle_id="b_naive", fetched_at=datetime(2026, 6, 1, 0, 0, 0), pinned=False)
    with pytest.raises(ValueError):
        select_snapshots_to_prune(old_10, now=_NOW, max_age_days=-1)
    with pytest.raises(ValueError):
        select_snapshots_to_prune(old_10, now=_NOW, min_keep_count=-1)
    with pytest.raises(ValueError):
        select_snapshots_to_prune(old_10, now=_NOW, max_age_days=True)
    with pytest.raises(ValueError):
        select_snapshots_to_prune(old_10, now=_NOW, min_keep_count=False)


def test_snapshot_store_relative_paths_reader_confinement_and_orphan_sweep(
    tmp_path: Path,
) -> None:
    """save_bundle uses relative POSIX paths, open_reader confines reads, prune sweeps orphans."""
    store_root = tmp_path / "snapshots"
    store = SnapshotStore(store_root)
    assert store.base_dir == store_root.resolve()

    doc_0 = _make_fetched_doc(b"<html>page 1 \xc3\xbc</html>", url="https://example.org/p1")
    doc_1 = _make_fetched_doc(
        b'{"items":[1,2]}',
        url="https://example.org/p2",
        content_type="application/json",
    )
    tz_plus_2 = timezone(timedelta(hours=2))

    bundle = store.save_bundle(
        "src_alpha",
        [doc_0, doc_1],
        fetched_at=_NOW.astimezone(tz_plus_2),
    )
    assert is_valid_ulid(bundle.bundle_id)
    assert bundle.source_id == "src_alpha"
    assert bundle.fetched_at == _NOW
    assert bundle.fetched_at.tzinfo == UTC
    assert [d.raw_bytes_path for d in bundle.documents] == ["doc_000.bin", "doc_001.bin"]
    assert all(not Path(d.raw_bytes_path).is_absolute() for d in bundle.documents)

    bundle_dir = store_root / "src_alpha" / bundle.bundle_id
    assert sorted(p.name for p in bundle_dir.iterdir()) == ["doc_000.bin", "doc_001.bin"]

    # Confined SnapshotReader reads exact bytes & UTF-8 text
    reader = store.open_reader(bundle)
    assert reader.bundle == bundle
    assert reader.read_bytes(bundle.documents[0]) == doc_0.raw_bytes
    assert reader.read_bytes("doc_001.bin") == doc_1.raw_bytes
    assert reader.read_text(bundle.documents[0]) == "<html>page 1 ü</html>"

    # Nested relative path inside bundle works when present
    xhr_dir = bundle_dir / "xhr"
    xhr_dir.mkdir()
    (xhr_dir / "resp_000.json").write_bytes(b'{"ok":true}')
    assert reader.read_bytes("xhr/resp_000.json") == b'{"ok":true}'

    # Reader rejects path traversal and absolute paths
    for bad_rel in ("../escape", "/etc/passwd", "xhr/../../escape", "a\\b", ""):
        with pytest.raises(ValueError):
            reader.read_bytes(bad_rel)

    # Missing file inside confined bundle raises FileNotFoundError
    with pytest.raises(FileNotFoundError):
        reader.read_bytes("doc_999.bin")

    # Unsafe source_id / bundle_id rejected BEFORE touching disk (Review Focus #5)
    existing_before = sorted(p.name for p in store_root.iterdir())
    bad_segments = [
        "../escape",
        "a/b",
        "a\\b",
        ".hidden",
        "..dotdot",
        "-leading-dash",
        "_leading_underscore",
        "has.dot",
        "has space",
        "trailing\n",
        "",
        "a" * 129,
    ]
    for bad in bad_segments:
        with pytest.raises(ValueError):
            store.save_bundle(bad, [doc_0], fetched_at=_NOW)
        with pytest.raises(ValueError):
            store.save_bundle("src_alpha", [doc_0], fetched_at=_NOW, bundle_id=bad)
        with pytest.raises(ValueError):
            store.delete_bundle_files(bad, bundle.bundle_id)
        with pytest.raises(ValueError):
            store.delete_bundle_files("src_alpha", bad)

    # open_reader also rejects unsafe source_id / bundle_id on a crafted SnapshotBundle
    evil_source_bundle = SnapshotBundle(
        bundle_id="valid_bundle",
        source_id="../escape",
        fetched_at=_NOW,
        documents=bundle.documents,
    )
    evil_bundle_id_bundle = SnapshotBundle(
        bundle_id="a/b",
        source_id="src_alpha",
        fetched_at=_NOW,
        documents=bundle.documents,
    )
    with pytest.raises(ValueError):
        store.open_reader(evil_source_bundle)
    with pytest.raises(ValueError):
        store.open_reader(evil_bundle_id_bundle)
    assert sorted(p.name for p in store_root.iterdir()) == existing_before

    # Orphan directory on disk absent from snapshots DB table is swept during prune_source
    db_path = tmp_path / "faren.db"
    conn = open_connection(db_path)
    try:
        run_migrations(conn)
        SourceRepository.insert(conn, _make_source_row("src_alpha"))
        SnapshotRepository.insert(conn, bundle)
        conn.commit()

        # Simulate a save_bundle whose DB insert later rolled back
        orphan_bundle = store.save_bundle("src_alpha", [doc_0], fetched_at=_NOW)
        orphan_dir = store_root / "src_alpha" / orphan_bundle.bundle_id
        assert orphan_dir.is_dir()

        # Also test prune_source rejects unsafe source_id before touching DB/disk
        with pytest.raises(ValueError):
            store.prune_source(conn, "../escape", now=_NOW)

        pruned_db_ids, swept_orphan_ids = store.prune_source(conn, "src_alpha", now=_NOW)
        conn.commit()

        assert pruned_db_ids == []
        assert swept_orphan_ids == [orphan_bundle.bundle_id]
        assert not orphan_dir.exists()
        assert bundle_dir.is_dir()
    finally:
        conn.close()


def test_snapshot_store_blocks_symlink_escapes_on_read_write_delete_and_prune(
    tmp_path: Path,
) -> None:
    """Symlinks inside or replacing bundle/source dirs cannot escape confinement."""
    store_root = tmp_path / "snapshots"
    store = SnapshotStore(store_root)

    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_secret = outside_dir / "secret.txt"
    outside_secret.write_bytes(b"TOP_SECRET_DATA")

    doc = _make_fetched_doc(b"legit-bytes")
    bundle = store.save_bundle("src_sym", [doc], fetched_at=_NOW, bundle_id="bundle_real")
    bundle_dir = store_root / "src_sym" / "bundle_real"

    # 1. File symlink escaping bundle root -> ValueError on read
    (bundle_dir / "doc_000.bin").unlink()
    (bundle_dir / "doc_000.bin").symlink_to(outside_secret)
    reader = store.open_reader(bundle)
    with pytest.raises(ValueError):
        reader.read_bytes(bundle.documents[0])

    # 2. Dangling symlink pointing outside bundle root -> ValueError (not FileNotFoundError)
    (bundle_dir / "doc_001.bin").symlink_to(tmp_path / "does_not_exist.txt")
    with pytest.raises(ValueError):
        reader.read_bytes("doc_001.bin")

    # 3. Subdirectory symlink escaping bundle root -> ValueError on read
    (bundle_dir / "xhr").symlink_to(outside_dir)
    with pytest.raises(ValueError):
        reader.read_bytes("xhr/secret.txt")

    # 4. Symlinked bundle_dir -> open_reader & delete_bundle_files raise ValueError, target safe
    sym_bundle_dir = store_root / "src_sym" / "bundle_symlink"
    sym_bundle_dir.symlink_to(outside_dir)
    sym_bundle = SnapshotBundle(
        bundle_id="bundle_symlink",
        source_id="src_sym",
        fetched_at=_NOW,
        documents=bundle.documents,
    )
    with pytest.raises(ValueError):
        store.open_reader(sym_bundle)
    with pytest.raises(ValueError):
        store.delete_bundle_files("src_sym", "bundle_symlink")
    assert outside_secret.read_bytes() == b"TOP_SECRET_DATA"

    # 5. Symlinked source_dir -> all operations raise ValueError, target untouched
    sym_source_dir = store_root / "src_symlink"
    sym_source_dir.symlink_to(outside_dir)
    with pytest.raises(ValueError):
        store.save_bundle("src_symlink", [doc], fetched_at=_NOW, bundle_id="b1")
    with pytest.raises(ValueError):
        store.delete_bundle_files("src_symlink", "b1")
    assert outside_secret.read_bytes() == b"TOP_SECRET_DATA"

    # 5b. Post-open_reader symlink swap of bundle_dir is rejected on subsequent read
    swap_bundle = store.save_bundle("src_sym", [doc], fetched_at=_NOW, bundle_id="bundle_swap")
    swap_reader = store.open_reader(swap_bundle)
    assert swap_reader.read_bytes("doc_000.bin") == b"legit-bytes"
    store.delete_bundle_files("src_sym", "bundle_swap")
    (store_root / "src_sym" / "bundle_swap").symlink_to(outside_dir)
    with pytest.raises(ValueError):
        swap_reader.read_bytes("secret.txt")
    (store_root / "src_sym" / "bundle_swap").unlink()

    # 6. Orphan sweep during prune_source never follows or deletes a symlink target in source_dir
    db_path = tmp_path / "sym.db"
    conn = open_connection(db_path)
    try:
        run_migrations(conn)
        SourceRepository.insert(conn, _make_source_row("src_sym"))
        SnapshotRepository.insert(conn, bundle)
        conn.commit()

        with pytest.raises(ValueError):
            store.prune_source(conn, "src_symlink", now=_NOW)

        pruned_ids, swept_ids = store.prune_source(conn, "src_sym", now=_NOW)
        conn.commit()
        assert pruned_ids == []
        assert "bundle_symlink" not in swept_ids
        assert outside_dir.is_dir()
        assert outside_secret.read_bytes() == b"TOP_SECRET_DATA"
    finally:
        conn.close()


def test_save_bundle_atomicity_validation_and_immutability(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """save_bundle validates upfront, rejects overwrites, and cleans up on mid-write failures."""
    store_root = tmp_path / "snapshots"
    store = SnapshotStore(store_root)
    doc_0 = _make_fetched_doc(b"first-doc", url="https://example.org/1")
    doc_1 = _make_fetched_doc(b"second-doc", url="https://example.org/2")

    # Empty documents rejected before creating store directory
    with pytest.raises(ValueError, match="documents"):
        store.save_bundle("src_atomic", [], fetched_at=_NOW)
    assert not store_root.exists()

    # Naive fetched_at rejected before creating store directory
    with pytest.raises(ValueError, match="naive"):
        store.save_bundle("src_atomic", [doc_0], fetched_at=datetime(2026, 6, 15, 12, 0, 0))
    assert not store_root.exists()

    # Invalid SnapshotDoc field (bad URL) fails Pydantic validation before touching disk
    bad_doc = _make_fetched_doc(b"bad", url="ftp://example.org/file")
    with pytest.raises(ValidationError):
        store.save_bundle("src_atomic", [bad_doc], fetched_at=_NOW)
    assert not store_root.exists()

    # Successful write + immutability guard (duplicate bundle_id raises FileExistsError)
    saved = store.save_bundle("src_atomic", [doc_0], fetched_at=_NOW, bundle_id="immutable_001")
    with pytest.raises(FileExistsError):
        store.save_bundle("src_atomic", [doc_1], fetched_at=_NOW, bundle_id="immutable_001")
    assert store.open_reader(saved).read_bytes("doc_000.bin") == b"first-doc"

    # Simulated failure during os.replace on second doc leaves no partial bundle or .tmp files
    real_replace = os.replace
    replace_calls = 0

    def _flaky_replace(src: Any, dst: Any) -> None:
        nonlocal replace_calls
        replace_calls += 1
        if replace_calls == 2:
            raise OSError("Simulated disk full during atomic replace")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _flaky_replace)
    with pytest.raises(OSError, match="Simulated disk full"):
        store.save_bundle(
            "src_atomic",
            [doc_0, doc_1],
            fetched_at=_NOW,
            bundle_id="failed_atomic_002",
        )
    assert not (store_root / "src_atomic" / "failed_atomic_002").exists()
    # Original immutable bundle remains intact
    assert (store_root / "src_atomic" / "immutable_001" / "doc_000.bin").read_bytes() == (
        b"first-doc"
    )


def test_prune_source_db_and_disk_retention_auto_protects_last_healthy_and_respects_tx(
    tmp_path: Path,
) -> None:
    """prune_source deletes DB+disk rows, auto-protects last_healthy_bundle_id, never commits."""
    store_root = tmp_path / "snapshots"
    store = SnapshotStore(store_root)
    db_path = tmp_path / "prune.db"
    conn = open_connection(db_path)

    try:
        run_migrations(conn)
        last_healthy_id = "snap_004"
        pinned_id = "snap_001"

        SourceRepository.insert(
            conn,
            _make_source_row("src_main", last_healthy_bundle_id=last_healthy_id),
        )
        SourceRepository.insert(conn, _make_source_row("src_other"))

        base_old = _NOW - timedelta(days=40)
        for idx in range(60):
            bid = f"snap_{idx:03d}"
            bundle = store.save_bundle(
                "src_main",
                [_make_fetched_doc(f"payload-{idx}".encode())],
                fetched_at=base_old + timedelta(seconds=idx),
                bundle_id=bid,
            )
            SnapshotRepository.insert(conn, bundle, pinned=(bid == pinned_id))

        # Unrelated source snapshot (40 days old, single item) must remain untouched
        other_bundle = store.save_bundle(
            "src_other",
            [_make_fetched_doc(b"other-source")],
            fetched_at=base_old,
            bundle_id="other_001",
        )
        SnapshotRepository.insert(conn, other_bundle)
        conn.commit()

        # Two orphan directories on disk for src_main
        orphan_rolled_back = store.save_bundle(
            "src_main",
            [_make_fetched_doc(b"rolled-back")],
            fetched_at=_NOW,
            bundle_id="orphan_tx_rollback",
        )
        stray_orphan_dir = store_root / "src_main" / "orphan_stray_dir"
        stray_orphan_dir.mkdir()
        (stray_orphan_dir / "doc_000.bin").write_bytes(b"stray")

        # Call prune_source WITHOUT manually passing protected_bundle_ids:
        # sources.last_healthy_bundle_id MUST still be automatically protected!
        pruned_db_ids, swept_orphan_ids = store.prune_source(conn, "src_main", now=_NOW)

        # Repositories & prune_source MUST NOT commit/rollback the caller's transaction
        assert conn.in_transaction is True
        conn.commit()

        expected_pruned = {f"snap_{i:03d}" for i in range(10)} - {pinned_id, last_healthy_id}
        assert set(pruned_db_ids) == expected_pruned
        assert len(pruned_db_ids) == 8
        assert swept_orphan_ids == sorted([orphan_rolled_back.bundle_id, "orphan_stray_dir"])

        # Verify DB state: 52 retained snapshots (latest 50 + pinned + last_healthy)
        remaining_rows = SnapshotRepository.list_for_source(conn, "src_main")
        remaining_ids = {row.bundle_id for row in remaining_rows}
        assert len(remaining_rows) == 52
        assert pinned_id in remaining_ids
        assert last_healthy_id in remaining_ids
        assert expected_pruned.isdisjoint(remaining_ids)

        # Verify disk state matches retained DB rows exactly
        disk_dirs = {p.name for p in (store_root / "src_main").iterdir()}
        assert disk_dirs == remaining_ids

        # Spot-check protected snapshots are still readable via open_reader
        for protected_id in (pinned_id, last_healthy_id):
            row = SnapshotRepository.get(conn, protected_id)
            assert row is not None
            idx_num = int(protected_id.split("_")[1])
            assert store.open_reader(row.bundle).read_bytes("doc_000.bin") == (
                f"payload-{idx_num}".encode()
            )

        # Unrelated source is completely unaffected
        assert SnapshotRepository.get(conn, "other_001") is not None
        assert (store_root / "src_other" / "other_001" / "doc_000.bin").read_bytes() == (
            b"other-source"
        )

        # delete_bundle_files is idempotent when already absent
        store.delete_bundle_files("src_main", "nonexistent_bundle_id")

        # prune_source on a source with no directory on disk handles missing dir cleanly
        SourceRepository.insert(conn, _make_source_row("src_nodisk"))
        for idx in range(3):
            nodisk_bundle = SnapshotBundle(
                bundle_id=f"nd_{idx:03d}",
                source_id="src_nodisk",
                fetched_at=base_old + timedelta(seconds=idx),
                documents=[
                    SnapshotDoc(
                        url="https://example.org/x",
                        content_type="text/html",
                        status_code=200,
                        sha256="a" * 64,
                        raw_bytes_path="doc_000.bin",
                    )
                ],
            )
            SnapshotRepository.insert(conn, nodisk_bundle)
        conn.commit()
        nd_pruned, nd_swept = store.prune_source(
            conn,
            "src_nodisk",
            now=_NOW,
            min_keep_count=1,
        )
        conn.commit()
        assert set(nd_pruned) == {"nd_000", "nd_001"}
        assert nd_swept == []
    finally:
        conn.close()


def test_prune_source_db_and_cleanup_files_enforce_commit_before_unlink(
    tmp_path: Path,
) -> None:
    """prune_source_db never unlinks disk files before commit; rollback preserves disk + DB."""
    store_root = tmp_path / "snapshots"
    store = SnapshotStore(store_root)
    db_path = tmp_path / "prune_split.db"
    conn = open_connection(db_path)

    try:
        run_migrations(conn)
        SourceRepository.insert(
            conn,
            _make_source_row("src_split", last_healthy_bundle_id="b_000"),
        )
        base_old = _NOW - timedelta(days=45)
        for idx in range(4):
            bid = f"b_{idx:03d}"
            bundle = store.save_bundle(
                "src_split",
                [_make_fetched_doc(f"doc-{idx}".encode())],
                fetched_at=base_old + timedelta(seconds=idx),
                bundle_id=bid,
            )
            SnapshotRepository.insert(conn, bundle, pinned=(bid == "b_001"))
        conn.commit()

        orphan_dir = store_root / "src_split" / "orphan_untracked"
        orphan_dir.mkdir()
        (orphan_dir / "doc_000.bin").write_bytes(b"orphan")

        # Phase 1: DB delete ONLY inside transaction, then rollback -> ZERO files deleted!
        pruned_before_rollback = store.prune_source_db(
            conn,
            "src_split",
            now=_NOW,
            min_keep_count=1,
        )
        assert pruned_before_rollback == ["b_002"]
        assert (store_root / "src_split" / "b_002" / "doc_000.bin").is_file()
        assert orphan_dir.is_dir()
        conn.rollback()

        # After rollback, b_002 is still present in BOTH DB and disk.
        assert SnapshotRepository.get(conn, "b_002") is not None
        assert (store_root / "src_split" / "b_002" / "doc_000.bin").is_file()

        # Phase 2: DB delete + COMMIT, then post-commit filesystem cleanup.
        pruned_ids = store.prune_source_db(
            conn,
            "src_split",
            now=_NOW,
            min_keep_count=1,
        )
        assert pruned_ids == ["b_002"]
        remaining_ids = {
            row.bundle_id for row in SnapshotRepository.list_for_source(conn, "src_split")
        }
        assert remaining_ids == {"b_000", "b_001", "b_003"}
        # Still untouched on disk until post-commit cleanup runs!
        assert (store_root / "src_split" / "b_002" / "doc_000.bin").is_file()
        conn.commit()

        swept_orphans = store.cleanup_pruned_and_orphan_files(
            "src_split",
            pruned_ids,
            remaining_ids,
        )
        assert swept_orphans == ["orphan_untracked"]
        assert not (store_root / "src_split" / "b_002").exists()
        assert not orphan_dir.exists()
        assert {p.name for p in (store_root / "src_split").iterdir()} == {
            "b_000",
            "b_001",
            "b_003",
        }
    finally:
        conn.close()


def test_snapshot_store_ephemeral_pin_refcounts_and_protects_db_and_disk_from_prune(
    tmp_path: Path,
) -> None:
    """In-memory ref-counted ephemeral pins protect snapshots across DB prune and disk cleanup."""
    store_root = tmp_path / "snapshots"
    store = SnapshotStore(store_root)
    conn = open_connection(tmp_path / "ephemeral_pin.db")
    try:
        run_migrations(conn)
        SourceRepository.insert(conn, _make_source_row("src_epin"))
        base_old = _NOW - timedelta(days=45)
        for idx in range(4):
            bid = f"ep_{idx:03d}"
            bundle = store.save_bundle(
                "src_epin",
                [_make_fetched_doc(f"ep-{idx}".encode())],
                fetched_at=base_old + timedelta(seconds=idx),
                bundle_id=bid,
            )
            SnapshotRepository.insert(conn, bundle)
        conn.commit()

        # Overlapping double pin on ep_000 (refcount = 2) + context manager pin on ep_001.
        store.add_ephemeral_pin("ep_000")
        store.add_ephemeral_pin("ep_000")
        assert store.ephemeral_pinned_bundle_ids() == frozenset({"ep_000"})

        with store.pin_bundle("ep_001"):
            assert store.ephemeral_pinned_bundle_ids() == frozenset({"ep_000", "ep_001"})
            pruned_ids, swept = store.prune_source(
                conn,
                "src_epin",
                now=_NOW,
                min_keep_count=1,
            )
            conn.commit()
            # Only ep_002 is pruned; ep_003 is newest, ep_000 and ep_001 are ephemerally pinned!
            assert pruned_ids == ["ep_002"]
            assert swept == []
            assert (store_root / "src_epin" / "ep_000" / "doc_000.bin").is_file()
            assert (store_root / "src_epin" / "ep_001" / "doc_000.bin").is_file()
            assert not (store_root / "src_epin" / "ep_002").exists()

            # Defense-in-depth: cleanup_pruned_and_orphan_files never deletes an ephemerally
            # pinned bundle even if passed in pruned_bundle_ids or absent from remaining_bundle_ids.
            store.cleanup_pruned_and_orphan_files("src_epin", ["ep_000"], frozenset({"ep_003"}))
            assert (store_root / "src_epin" / "ep_000" / "doc_000.bin").is_file()
            assert (store_root / "src_epin" / "ep_001" / "doc_000.bin").is_file()

        # Exiting context manager releases ep_001; releasing ep_000 once still keeps refcount = 1.
        assert store.ephemeral_pinned_bundle_ids() == frozenset({"ep_000"})
        store.remove_ephemeral_pin("ep_000")
        assert store.ephemeral_pinned_bundle_ids() == frozenset({"ep_000"})

        pruned_ids_2, _ = store.prune_source(conn, "src_epin", now=_NOW, min_keep_count=1)
        conn.commit()
        assert pruned_ids_2 == ["ep_001"]
        assert (store_root / "src_epin" / "ep_000" / "doc_000.bin").is_file()

        # Second release drops refcount to 0; extra remove is a safe no-op.
        store.remove_ephemeral_pin("ep_000")
        store.remove_ephemeral_pin("ep_000")
        assert store.ephemeral_pinned_bundle_ids() == frozenset()

        pruned_ids_3, _ = store.prune_source(conn, "src_epin", now=_NOW, min_keep_count=1)
        conn.commit()
        assert pruned_ids_3 == ["ep_000"]
        assert not (store_root / "src_epin" / "ep_000").exists()
    finally:
        conn.close()


def test_snapshot_store_exports_and_import_boundaries() -> None:
    """faren.fetch re-exports SnapshotStore symbols and forbids API/LLM imports."""
    assert DEFAULT_RETENTION_DAYS is ModuleDefaultRetentionDays
    assert DEFAULT_MIN_KEEP_SNAPSHOTS is ModuleDefaultMinKeep
    assert SnapshotMeta is ModuleSnapshotMeta
    assert SnapshotStore is ModuleSnapshotStore
    assert select_snapshots_to_prune is module_select_snapshots_to_prune

    fetch_dir = Path(__file__).resolve().parent.parent / "faren" / "fetch"
    forbidden_roots = {"openai", "anthropic"}

    for filename in ("__init__.py", "snapshot_store.py"):
        source = (fetch_dir / filename).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=filename)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden_roots
                    assert not alias.name.startswith("faren.api")
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden_roots
                assert not node.module.startswith("faren.api")
