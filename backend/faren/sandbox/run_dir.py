"""Per-run sandbox directory staging, ADR-001 R2 permissions, and cleanup."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from faren.sandbox.base import SnapshotReader
from faren.sandbox.docker_config import build_container_name
from faren.sources.models import SnapshotBundle, validate_relative_snapshot_path
from faren.time import format_sqlite_utc

MANIFEST_SCHEMA_VERSION: int = 1
RUN_DIR_MODE: int = 0o700
IN_DIR_MODE: int = 0o755
IN_FILE_MODE: int = 0o644
OUT_FILE_MODE: int = 0o666

_O_NOFOLLOW: int = int(getattr(os, "O_NOFOLLOW", 0))


@dataclass(frozen=True, slots=True)
class StagedRunDir:
    """Immutable host paths for a staged per-run Docker sandbox directory."""

    run_dir: Path
    in_dir: Path
    files_dir: Path
    manifest_path: Path
    extractor_path: Path
    output_path: Path
    logs_path: Path


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _validate_run_base_dir(run_base_dir: Path) -> Path:
    if not isinstance(run_base_dir, Path):
        raise TypeError(f"run_base_dir must be a Path, got {type(run_base_dir).__name__}")
    raw_str = str(run_base_dir)
    if not raw_str or not raw_str.strip():
        raise ValueError("run_base_dir must not be empty or whitespace-only")
    if "\x00" in raw_str or _has_control_chars(raw_str):
        raise ValueError(f"run_base_dir must not contain control characters: {run_base_dir!r}")

    resolved = run_base_dir.expanduser().resolve()
    if resolved == resolved.parent:
        raise ValueError(f"run_base_dir must not be filesystem root: {run_base_dir!r}")
    resolved_str = str(resolved)
    if ":" in resolved_str or _has_control_chars(resolved_str):
        raise ValueError(
            "run_base_dir must not contain ':' or control characters "
            f"for Docker -v mount: {run_base_dir!r}"
        )
    if resolved.exists() and not resolved.is_dir():
        raise ValueError(f"run_base_dir exists and is not a directory: {resolved}")
    return resolved


def _validate_extractor_source(extractor_source: str) -> str:
    if not isinstance(extractor_source, str):
        raise TypeError(f"extractor_source must be a str, got {type(extractor_source).__name__}")
    if not extractor_source.strip():
        raise ValueError("extractor_source must not be empty or whitespace-only")
    if "\x00" in extractor_source:
        raise ValueError("extractor_source must not contain NUL bytes")
    return extractor_source


def _validate_max_records(max_records: int) -> int:
    if isinstance(max_records, bool) or not isinstance(max_records, int) or max_records < 1:
        raise ValueError(f"max_records must be an integer >= 1, got {max_records!r}")
    return max_records


def _write_new_file_with_mode(path: Path, data: bytes, mode: int) -> None:
    """Create a new regular file without following symlinks and explicitly set ``mode``."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW
    fd = os.open(path, flags, mode)
    try:
        handle = os.fdopen(fd, "wb")
    except BaseException:
        os.close(fd)
        raise
    with handle:
        handle.write(data)
    os.chmod(path, mode)


def _ensure_confined_subdir(files_root: Path, dir_parts: list[str], rel_path: str) -> Path:
    current = files_root
    for part in dir_parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(
                f"Symlink component {part!r} in snapshot path {rel_path!r} is forbidden"
            )
        if not current.exists():
            current.mkdir(mode=IN_DIR_MODE, exist_ok=False)
        elif not current.is_dir():
            raise ValueError(
                f"Snapshot path {rel_path!r} conflicts with existing non-directory "
                f"component {part!r}"
            )
        os.chmod(current, IN_DIR_MODE)

    resolved_current = current.resolve()
    if resolved_current != files_root and not resolved_current.is_relative_to(files_root):
        raise ValueError(f"Resolved snapshot directory for {rel_path!r} escapes files root")
    return current


def _stage_snapshot_file(files_root: Path, rel_path: str, payload: bytes) -> Path:
    normalized = validate_relative_snapshot_path(rel_path)
    parts = normalized.split("/")
    parent_dir = _ensure_confined_subdir(files_root, parts[:-1], normalized)
    target_path = parent_dir / parts[-1]

    if target_path.is_symlink():
        raise ValueError(f"Symlink target in snapshot path {normalized!r} is forbidden")
    if target_path.exists():
        if target_path.is_dir():
            raise ValueError(f"Snapshot path {normalized!r} conflicts with existing directory")
        raise ValueError(f"Snapshot path {normalized!r} already exists")

    resolved_target = target_path.resolve()
    if resolved_target == files_root or not resolved_target.is_relative_to(files_root):
        raise ValueError(f"Resolved snapshot path {normalized!r} escapes files root")

    _write_new_file_with_mode(target_path, payload, IN_FILE_MODE)
    return target_path


def _build_manifest_payload(bundle: SnapshotBundle, max_records: int) -> dict[str, Any]:
    if not bundle.documents:
        raise ValueError("bundle.documents must not be empty")

    documents_payload: list[dict[str, Any]] = []
    for doc in bundle.documents:
        doc_rel_path = validate_relative_snapshot_path(doc.raw_bytes_path)
        xhr_payloads: list[dict[str, Any]] = []
        for xhr in doc.captured_xhr:
            xhr_rel_path = validate_relative_snapshot_path(xhr.raw_bytes_path)
            xhr_payloads.append(
                {
                    "url": xhr.url,
                    "method": xhr.method,
                    "status_code": xhr.status_code,
                    "content_type": xhr.content_type,
                    "body_sha256": xhr.body_sha256,
                    "raw_bytes_path": xhr_rel_path,
                }
            )
        documents_payload.append(
            {
                "url": doc.url,
                "content_type": doc.content_type,
                "status_code": doc.status_code,
                "sha256": doc.sha256,
                "raw_bytes_path": doc_rel_path,
                "captured_xhr": xhr_payloads,
            }
        )

    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "bundle_id": bundle.bundle_id,
        "source_id": bundle.source_id,
        "fetched_at": format_sqlite_utc(bundle.fetched_at),
        "documents": documents_payload,
        "max_records": max_records,
    }


def cleanup_run_dir(run_dir: Path) -> None:
    """Best-effort recursive removal of a staged per-run directory (never follows symlinks)."""
    if not isinstance(run_dir, Path):
        return
    try:
        if run_dir.is_symlink():
            return
        resolved = run_dir.resolve()
        if resolved == resolved.parent:
            return
    except OSError:
        return
    shutil.rmtree(run_dir, ignore_errors=True)


def prepare_run_dir(
    *,
    run_base_dir: Path,
    run_id: str,
    extractor_source: str,
    bundle: SnapshotBundle,
    reader: SnapshotReader,
    max_records: int,
) -> StagedRunDir:
    """Stage an isolated per-run sandbox directory with explicit ``ADR-001`` R2 permissions.

    Layout matches ``harness.py`` and ``build_docker_argv``:
    - ``<run_dir>`` (``0o700``): unique ``faren-sb-<run_id>-<suffix>`` directory under
      ``run_base_dir`` so orphan reaping can sweep stale ``faren-sb-*`` directories safely.
    - ``<run_dir>/in`` (``0o755``), ``<run_dir>/in/files`` and subdirs (``0o755``).
    - ``<run_dir>/in/manifest.json``, ``<run_dir>/in/extractor.py``, and copied snapshot files
      under ``<run_dir>/in/files/<rel_path>`` (``0o644``).
    - Pre-created empty ``<run_dir>/output.json`` and ``<run_dir>/logs.jsonl`` (``0o666``) so
      container UID ``10001:10001`` can write them inside the ``0o700`` ``run_dir`` regardless of
      the host process ``umask``.

    Cleans up ``run_dir`` automatically if any staging step raises.
    """
    resolved_base = _validate_run_base_dir(run_base_dir)
    container_name = build_container_name(run_id)
    validated_source = _validate_extractor_source(extractor_source)
    if not isinstance(bundle, SnapshotBundle):
        raise TypeError(f"bundle must be a SnapshotBundle, got {type(bundle).__name__}")
    if not isinstance(reader, SnapshotReader):
        raise TypeError(f"reader must be a SnapshotReader, got {type(reader).__name__}")
    if reader.bundle.bundle_id != bundle.bundle_id or reader.bundle.source_id != bundle.source_id:
        raise ValueError(
            "reader.bundle identity does not match bundle "
            f"({reader.bundle.source_id}/{reader.bundle.bundle_id} != "
            f"{bundle.source_id}/{bundle.bundle_id})"
        )
    validated_max_records = _validate_max_records(max_records)
    manifest_payload = _build_manifest_payload(bundle, validated_max_records)
    manifest_bytes = (
        json.dumps(manifest_payload, allow_nan=False, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")
    extractor_bytes = validated_source.encode("utf-8")

    resolved_base.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix=f"{container_name}-", dir=resolved_base))
    try:
        os.chmod(run_dir, RUN_DIR_MODE)

        in_dir = run_dir / "in"
        in_dir.mkdir(mode=IN_DIR_MODE, exist_ok=False)
        os.chmod(in_dir, IN_DIR_MODE)

        files_dir = in_dir / "files"
        files_dir.mkdir(mode=IN_DIR_MODE, exist_ok=False)
        os.chmod(files_dir, IN_DIR_MODE)
        resolved_files_dir = files_dir.resolve()

        staged_paths: set[str] = set()
        for doc in bundle.documents:
            doc_rel_path = validate_relative_snapshot_path(doc.raw_bytes_path)
            if doc_rel_path not in staged_paths:
                doc_bytes = reader.read_bytes(doc)
                _stage_snapshot_file(resolved_files_dir, doc_rel_path, doc_bytes)
                staged_paths.add(doc_rel_path)

            for xhr in doc.captured_xhr:
                xhr_rel_path = validate_relative_snapshot_path(xhr.raw_bytes_path)
                if xhr_rel_path not in staged_paths:
                    xhr_bytes = reader.read_bytes(xhr)
                    _stage_snapshot_file(resolved_files_dir, xhr_rel_path, xhr_bytes)
                    staged_paths.add(xhr_rel_path)

        manifest_path = in_dir / "manifest.json"
        _write_new_file_with_mode(manifest_path, manifest_bytes, IN_FILE_MODE)

        extractor_path = in_dir / "extractor.py"
        _write_new_file_with_mode(extractor_path, extractor_bytes, IN_FILE_MODE)

        output_path = run_dir / "output.json"
        _write_new_file_with_mode(output_path, b"", OUT_FILE_MODE)

        logs_path = run_dir / "logs.jsonl"
        _write_new_file_with_mode(logs_path, b"", OUT_FILE_MODE)

        return StagedRunDir(
            run_dir=run_dir,
            in_dir=in_dir,
            files_dir=files_dir,
            manifest_path=manifest_path,
            extractor_path=extractor_path,
            output_path=output_path,
            logs_path=logs_path,
        )
    except BaseException:
        cleanup_run_dir(run_dir)
        raise


__all__ = [
    "IN_DIR_MODE",
    "IN_FILE_MODE",
    "MANIFEST_SCHEMA_VERSION",
    "OUT_FILE_MODE",
    "RUN_DIR_MODE",
    "StagedRunDir",
    "cleanup_run_dir",
    "prepare_run_dir",
]
