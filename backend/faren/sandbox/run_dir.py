"""Per-run sandbox directory staging (ADR-001 R2), cleanup, and hardened output reading (R3)."""

from __future__ import annotations

import errno
import json
import math
import os
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from faren.sandbox.base import SandboxLogEntry, SnapshotReader
from faren.sandbox.docker_config import build_container_name
from faren.sources.models import SnapshotBundle, validate_relative_snapshot_path
from faren.time import format_sqlite_utc

MANIFEST_SCHEMA_VERSION: int = 1
RUN_DIR_MODE: int = 0o700
IN_DIR_MODE: int = 0o755
IN_FILE_MODE: int = 0o644
OUT_FILE_MODE: int = 0o666

DEFAULT_MAX_LOG_BYTES: int = 1_048_576
DEFAULT_MAX_LOG_ENTRIES: int = 1_000
MAX_JSON_DEPTH: int = 64
INT_MAX_STR_DIGITS: int = 4_300

_O_NOFOLLOW: int = int(getattr(os, "O_NOFOLLOW", 0))
_O_NONBLOCK: int = int(getattr(os, "O_NONBLOCK", 0))

ParsedSandboxStatus = Literal["ok", "validation_error", "oversized_output"]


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


@dataclass(frozen=True, slots=True)
class ParsedSandboxOutput:
    """Validated host-side result parsed from sandbox ``output.json`` and ``logs.jsonl``."""

    status: ParsedSandboxStatus
    records: list[dict[str, Any]] = field(default_factory=list)
    logs: list[SandboxLogEntry] = field(default_factory=list)
    error_detail: str = ""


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


def _validate_positive_int(value: int, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field_name} must be an integer >= 1, got {value!r}")
    return value


def _validate_max_records(max_records: int) -> int:
    return _validate_positive_int(max_records, "max_records")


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


def _enforce_int_max_str_digits() -> None:
    current_limit = sys.get_int_max_str_digits()
    if current_limit == 0 or current_limit > INT_MAX_STR_DIGITS:
        sys.set_int_max_str_digits(INT_MAX_STR_DIGITS)


def _reject_non_finite(constant: str) -> Any:
    raise ValueError(f"Non-finite JSON constant is not allowed: {constant!r}")


def _parse_finite_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError(f"Non-finite JSON float literal is not allowed: {raw!r}")
    return value


def _parse_bounded_int(raw: str) -> int:
    digits = raw[1:] if raw.startswith("-") else raw
    if len(digits) > INT_MAX_STR_DIGITS:
        raise ValueError(
            f"JSON integer literal exceeds maximum allowed digits ({INT_MAX_STR_DIGITS})"
        )
    return int(raw)


def _exceeds_max_json_depth(value: Any, max_depth: int) -> bool:
    """Iteratively check container nesting depth without risking host RecursionError."""
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        current, depth = stack.pop()
        if depth > max_depth:
            return True
        if isinstance(current, dict):
            next_depth = depth + 1
            for child in current.values():
                if isinstance(child, (dict, list)):
                    stack.append((child, next_depth))
        elif isinstance(current, list):
            next_depth = depth + 1
            for child in current:
                if isinstance(child, (dict, list)):
                    stack.append((child, next_depth))
    return False


def _open_regular_file_nofollow(
    path: Path,
    *,
    allow_missing: bool,
    label: str,
) -> tuple[int | None, os.stat_result | None, str]:
    """Open ``path`` read-only without following symlinks and verify it is a regular file."""
    flags = os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        if allow_missing:
            return None, None, ""
        return None, None, f"Sandbox {label} file is missing: {path.name}"
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None, None, f"Sandbox {label} path must not be a symlink: {path.name}"
        return None, None, f"Failed to open sandbox {label} file {path.name}: {exc}"

    try:
        file_stat = os.fstat(fd)
    except OSError as exc:
        os.close(fd)
        return None, None, f"Failed to stat sandbox {label} file {path.name}: {exc}"

    if not stat.S_ISREG(file_stat.st_mode):
        os.close(fd)
        return None, None, f"Sandbox {label} path must be a regular file: {path.name}"

    return fd, file_stat, ""


def _read_sandbox_logs(
    logs_path: Path,
    *,
    max_log_bytes: int,
    max_log_entries: int,
) -> tuple[list[SandboxLogEntry] | None, str]:
    """Read and parse ``logs.jsonl`` with O_NOFOLLOW, regular-file check, and byte/entry caps."""
    fd, file_stat, open_error = _open_regular_file_nofollow(
        logs_path,
        allow_missing=True,
        label="logs",
    )
    if open_error:
        return None, open_error
    if fd is None or file_stat is None:
        return [], ""

    try:
        handle = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise

    try:
        with handle:
            raw_bytes = handle.read(max_log_bytes + 1)
    except OSError as exc:
        return None, f"Failed to read sandbox logs file {logs_path.name}: {exc}"

    truncated = len(raw_bytes) > max_log_bytes
    if truncated:
        raw_bytes = raw_bytes[:max_log_bytes]
        if raw_bytes and not raw_bytes.endswith(b"\n"):
            last_newline = raw_bytes.rfind(b"\n")
            raw_bytes = raw_bytes[:last_newline] if last_newline >= 0 else b""

    if not raw_bytes:
        return [], ""

    _enforce_int_max_str_digits()
    entries: list[SandboxLogEntry] = []
    # Split strictly on LF (b"\n") so Unicode U+2028/U+2029 inside JSON strings are never broken.
    for raw_line in raw_bytes.split(b"\n"):
        if len(entries) >= max_log_entries:
            break
        if raw_line.endswith(b"\r"):
            raw_line = raw_line[:-1]
        if not raw_line.strip():
            continue
        try:
            line_text = raw_line.decode("utf-8")
            parsed_line: Any = json.loads(
                line_text,
                parse_constant=_reject_non_finite,
                parse_float=_parse_finite_float,
                parse_int=_parse_bounded_int,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError, MemoryError):
            continue
        if not isinstance(parsed_line, dict):
            continue
        try:
            entry = SandboxLogEntry.model_validate(parsed_line, strict=True)
        except ValidationError:
            continue
        entries.append(entry)

    return entries, ""


def read_sandbox_outputs(
    *,
    output_path: Path,
    logs_path: Path,
    max_output_bytes: int,
    max_records: int,
    max_log_bytes: int = DEFAULT_MAX_LOG_BYTES,
    max_log_entries: int = DEFAULT_MAX_LOG_ENTRIES,
) -> ParsedSandboxOutput:
    """Read and validate untrusted sandbox ``output.json`` and ``logs.jsonl`` (ADR-001 R3).

    Hardening guarantees:
    - Opens both paths with ``O_RDONLY | O_NOFOLLOW | O_NONBLOCK`` and verifies regular-file
      ``stat.S_ISREG(fstat(fd).st_mode)`` so symlinks, directories, FIFOs, and device nodes are
      rejected without following or blocking.
    - Rejects ``output_path`` via ``st_size > max_output_bytes`` BEFORE reading bytes into memory,
      and still bounds the subsequent read to ``max_output_bytes + 1`` to defeat TOCTOU growth.
    - Rejects non-finite constants (``NaN``/``Infinity``), overflowing floats, giant integer
      literals (``sys.set_int_max_str_digits`` + bounded ``parse_int``), deeply nested JSON
      (``RecursionError`` + iterative depth cap), invalid UTF-8, empty files, non-list roots,
      non-dict record items, non-string keys, and ``len(records) > max_records``.
    - Bounds ``logs.jsonl`` to ``max_log_bytes`` and ``max_log_entries``, splitting strictly on
      ``\\n`` and skipping corrupt/hostile lines without crashing or failing valid records.
    """
    if not isinstance(output_path, Path):
        raise TypeError(f"output_path must be a Path, got {type(output_path).__name__}")
    if not isinstance(logs_path, Path):
        raise TypeError(f"logs_path must be a Path, got {type(logs_path).__name__}")
    validated_max_output_bytes = _validate_positive_int(max_output_bytes, "max_output_bytes")
    validated_max_records = _validate_max_records(max_records)
    validated_max_log_bytes = _validate_positive_int(max_log_bytes, "max_log_bytes")
    validated_max_log_entries = _validate_positive_int(max_log_entries, "max_log_entries")

    parsed_logs, logs_error = _read_sandbox_logs(
        logs_path,
        max_log_bytes=validated_max_log_bytes,
        max_log_entries=validated_max_log_entries,
    )
    if logs_error or parsed_logs is None:
        return ParsedSandboxOutput(
            status="validation_error",
            records=[],
            logs=[],
            error_detail=logs_error or "Failed to read sandbox logs",
        )

    fd, file_stat, output_error = _open_regular_file_nofollow(
        output_path,
        allow_missing=False,
        label="output",
    )
    if output_error or fd is None or file_stat is None:
        return ParsedSandboxOutput(
            status="validation_error",
            records=[],
            logs=parsed_logs,
            error_detail=output_error or "Failed to open sandbox output",
        )

    if file_stat.st_size > validated_max_output_bytes:
        os.close(fd)
        return ParsedSandboxOutput(
            status="oversized_output",
            records=[],
            logs=parsed_logs,
            error_detail=(
                f"Sandbox output file ({file_stat.st_size} bytes) exceeds "
                f"max_output_bytes ({validated_max_output_bytes})"
            ),
        )

    try:
        handle = os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise

    try:
        with handle:
            raw_bytes = handle.read(validated_max_output_bytes + 1)
    except OSError as exc:
        return ParsedSandboxOutput(
            status="validation_error",
            records=[],
            logs=parsed_logs,
            error_detail=f"Failed to read sandbox output file {output_path.name}: {exc}",
        )

    if len(raw_bytes) > validated_max_output_bytes:
        return ParsedSandboxOutput(
            status="oversized_output",
            records=[],
            logs=parsed_logs,
            error_detail=(
                f"Sandbox output exceeded max_output_bytes ({validated_max_output_bytes}) "
                "during read"
            ),
        )

    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        return ParsedSandboxOutput(
            status="validation_error",
            records=[],
            logs=parsed_logs,
            error_detail=f"Sandbox output is not valid UTF-8: {exc}",
        )

    if not raw_text.strip():
        return ParsedSandboxOutput(
            status="validation_error",
            records=[],
            logs=parsed_logs,
            error_detail="Sandbox output file is empty",
        )

    _enforce_int_max_str_digits()
    try:
        parsed: Any = json.loads(
            raw_text,
            parse_constant=_reject_non_finite,
            parse_float=_parse_finite_float,
            parse_int=_parse_bounded_int,
        )
    except (json.JSONDecodeError, RecursionError, ValueError, MemoryError) as exc:
        return ParsedSandboxOutput(
            status="validation_error",
            records=[],
            logs=parsed_logs,
            error_detail=f"Sandbox output is not valid JSON: {type(exc).__name__}: {exc}",
        )

    if not isinstance(parsed, list):
        return ParsedSandboxOutput(
            status="validation_error",
            records=[],
            logs=parsed_logs,
            error_detail=(
                f"Sandbox output must be a JSON list of objects, got {type(parsed).__name__}"
            ),
        )

    if len(parsed) > validated_max_records:
        return ParsedSandboxOutput(
            status="validation_error",
            records=[],
            logs=parsed_logs,
            error_detail=(
                f"Extracted {len(parsed)} records, exceeding max_records ({validated_max_records})"
            ),
        )

    if _exceeds_max_json_depth(parsed, MAX_JSON_DEPTH):
        return ParsedSandboxOutput(
            status="validation_error",
            records=[],
            logs=parsed_logs,
            error_detail=f"Sandbox output exceeds maximum JSON nesting depth ({MAX_JSON_DEPTH})",
        )

    validated_records: list[dict[str, Any]] = []
    for idx, item in enumerate(parsed):
        if not isinstance(item, dict):
            return ParsedSandboxOutput(
                status="validation_error",
                records=[],
                logs=parsed_logs,
                error_detail=f"Record at index {idx} has type {type(item).__name__}; expected dict",
            )
        for key in item:
            if not isinstance(key, str):
                return ParsedSandboxOutput(
                    status="validation_error",
                    records=[],
                    logs=parsed_logs,
                    error_detail=(
                        f"Record at index {idx} contains non-string key of type "
                        f"{type(key).__name__}"
                    ),
                )
        validated_records.append(item)

    return ParsedSandboxOutput(
        status="ok",
        records=validated_records,
        logs=parsed_logs,
        error_detail="",
    )


__all__ = [
    "DEFAULT_MAX_LOG_BYTES",
    "DEFAULT_MAX_LOG_ENTRIES",
    "IN_DIR_MODE",
    "IN_FILE_MODE",
    "INT_MAX_STR_DIGITS",
    "MANIFEST_SCHEMA_VERSION",
    "MAX_JSON_DEPTH",
    "OUT_FILE_MODE",
    "RUN_DIR_MODE",
    "ParsedSandboxOutput",
    "ParsedSandboxStatus",
    "StagedRunDir",
    "cleanup_run_dir",
    "prepare_run_dir",
    "read_sandbox_outputs",
]
