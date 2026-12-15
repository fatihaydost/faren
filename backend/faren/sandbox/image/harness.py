"""Container-only sandbox harness executing untrusted extractors against staged snapshots.

Baked into the sandbox image at ``/opt/faren/harness.py`` and never imported by host code.
Uses strictly Python standard library modules so the image requires zero host ``faren`` imports.
"""

from __future__ import annotations

import argparse
import errno
import inspect
import json
import os
import posixpath
import signal
import stat
import sys
import traceback
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

EXIT_OK: int = 0
EXIT_EXTRACTOR_ERROR: int = 1
EXIT_VALIDATION_ERROR: int = 65
EXIT_OVERSIZED_OUTPUT: int = 66

DEFAULT_MAX_RECORDS: int = 10_000
INT_MAX_STR_DIGITS: int = 4_300

_VALID_LOG_LEVELS: frozenset[str] = frozenset({"debug", "info", "warn", "error"})
_O_NOFOLLOW: int = int(getattr(os, "O_NOFOLLOW", 0))
_O_DIRECTORY: int = int(getattr(os, "O_DIRECTORY", 0))


def _has_windows_drive_prefix(value: str) -> bool:
    return (
        len(value) >= 2 and value[1] == ":" and value[0].isascii() and value[0].isalpha()
    ) or bool(PureWindowsPath(value).drive)


def _validate_relative_snapshot_path(value: str) -> str:
    """Validate that ``value`` is a strictly relative, normalized POSIX path."""
    if not isinstance(value, str):
        raise ValueError("raw_bytes_path must be a string")
    if not value or not value.strip():
        raise ValueError("raw_bytes_path must not be empty or whitespace-only")
    if value != value.strip():
        raise ValueError("raw_bytes_path must not have leading or trailing whitespace")
    if "\x00" in value:
        raise ValueError("raw_bytes_path must not contain NUL bytes")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError("raw_bytes_path must not contain control characters")
    if "\\" in value:
        raise ValueError("raw_bytes_path must use POSIX '/' separators (backslashes forbidden)")
    if value.startswith("/"):
        raise ValueError("raw_bytes_path must be relative (leading '/' is forbidden)")
    if _has_windows_drive_prefix(value):
        raise ValueError("raw_bytes_path must not contain a Windows drive prefix")

    segments = value.split("/")
    for segment in segments:
        if not segment or not segment.strip():
            raise ValueError("raw_bytes_path must not contain empty or whitespace-only segments")
        if segment in {".", ".."}:
            raise ValueError("raw_bytes_path must be normalized and must not contain '.' or '..'")

    if PurePosixPath(value).is_absolute() or posixpath.normpath(value) != value:
        raise ValueError("raw_bytes_path must be a normalized relative POSIX path")

    return value


def _require_str(mapping: dict[str, Any], key: str, *, non_blank: bool = True) -> str:
    value = mapping.get(key)
    if not isinstance(value, str):
        raise ValueError(f"manifest field {key!r} must be a string")
    if non_blank and not value.strip():
        raise ValueError(f"manifest field {key!r} must not be empty or whitespace-only")
    return value


def _require_int(mapping: dict[str, Any], key: str, *, minimum: int | None = None) -> int:
    value = mapping.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"manifest field {key!r} must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"manifest field {key!r} must be >= {minimum}")
    return value


def _parse_utc_datetime(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError(
            f"manifest.fetched_at must be an ISO-8601 string, got {type(value).__name__}"
        )
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("manifest.fetched_at must be timezone-aware")
    return parsed.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class CapturedXHR:
    """Immutable duck-typed mirror of host ``faren.sources.models.CapturedXHR``."""

    url: str
    method: str
    status_code: int
    content_type: str
    body_sha256: str
    raw_bytes_path: str


@dataclass(frozen=True, slots=True)
class SnapshotDoc:
    """Immutable duck-typed mirror of host ``faren.sources.models.SnapshotDoc``."""

    url: str
    content_type: str
    status_code: int
    sha256: str
    raw_bytes_path: str
    captured_xhr: tuple[CapturedXHR, ...] = ()


@dataclass(frozen=True, slots=True)
class SnapshotBundle:
    """Immutable duck-typed mirror of host ``faren.sources.models.SnapshotBundle``."""

    bundle_id: str
    source_id: str
    fetched_at: datetime
    documents: tuple[SnapshotDoc, ...]


def _read_confined_file(files_root: Path, rel_path: str) -> bytes:
    """Read raw bytes strictly confined under ``files_root`` without following symlinks."""
    normalized = _validate_relative_snapshot_path(rel_path)
    resolved_root = files_root.resolve()
    parts = normalized.split("/")

    current = resolved_root
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(
                f"Symlink component {part!r} in snapshot path {rel_path!r} is forbidden"
            )
    resolved_target = current.resolve()
    if resolved_target == resolved_root or not resolved_target.is_relative_to(resolved_root):
        raise ValueError(f"Resolved snapshot path {rel_path!r} escapes snapshot files root")

    dir_fd = os.open(resolved_root, os.O_RDONLY | _O_DIRECTORY)
    try:
        for segment in parts[:-1]:
            try:
                next_fd = os.open(
                    segment,
                    os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW,
                    dir_fd=dir_fd,
                )
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise ValueError(
                        f"Symlink traversal is forbidden for snapshot path: {rel_path!r}"
                    ) from exc
                raise
            os.close(dir_fd)
            dir_fd = next_fd

        try:
            file_fd = os.open(parts[-1], os.O_RDONLY | _O_NOFOLLOW, dir_fd=dir_fd)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ValueError(
                    f"Symlink traversal is forbidden for snapshot file: {rel_path!r}"
                ) from exc
            raise
    finally:
        os.close(dir_fd)

    try:
        file_stat = os.fstat(file_fd)
        if stat.S_ISDIR(file_stat.st_mode):
            raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), rel_path)
        if not stat.S_ISREG(file_stat.st_mode):
            raise ValueError(f"Snapshot path {rel_path!r} is not a regular file")
    except BaseException:
        os.close(file_fd)
        raise

    with os.fdopen(file_fd, "rb") as handle:
        return handle.read()


class SnapshotReader:
    """Immutable read-only duck-typed ``SnapshotReader`` confined to ``<in_dir>/files/``."""

    __slots__ = ("_bundle", "_files_root")

    _bundle: SnapshotBundle
    _files_root: Path

    def __init__(self, bundle: SnapshotBundle, files_root: Path) -> None:
        object.__setattr__(self, "_bundle", bundle)
        object.__setattr__(self, "_files_root", files_root.resolve())

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("SnapshotReader is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("SnapshotReader is immutable")

    def __repr__(self) -> str:
        return (
            f"SnapshotReader(bundle_id={self._bundle.bundle_id!r}, "
            f"source_id={self._bundle.source_id!r})"
        )

    @property
    def bundle(self) -> SnapshotBundle:
        """Return the immutable ``SnapshotBundle`` metadata for this run."""
        return self._bundle

    def _resolve_rel_path(self, doc_or_rel_path: SnapshotDoc | CapturedXHR | str) -> str:
        if isinstance(doc_or_rel_path, (SnapshotDoc, CapturedXHR)):
            rel_path = doc_or_rel_path.raw_bytes_path
        elif isinstance(doc_or_rel_path, str):
            rel_path = doc_or_rel_path
        else:
            raise TypeError(
                "doc_or_rel_path must be a SnapshotDoc, CapturedXHR, or str; "
                f"got {type(doc_or_rel_path).__name__}"
            )
        return _validate_relative_snapshot_path(rel_path)

    def read_bytes(self, doc_or_rel_path: SnapshotDoc | CapturedXHR | str) -> bytes:
        """Read raw bytes for a ``SnapshotDoc``, ``CapturedXHR``, or relative POSIX path."""
        rel_path = self._resolve_rel_path(doc_or_rel_path)
        return _read_confined_file(self._files_root, rel_path)

    def read_text(
        self,
        doc_or_rel_path: SnapshotDoc | CapturedXHR | str,
        encoding: str = "utf-8",
    ) -> str:
        """Read and decode text for a ``SnapshotDoc``, ``CapturedXHR``, or relative POSIX path."""
        return self.read_bytes(doc_or_rel_path).decode(encoding)


def _load_manifest(manifest_path: Path) -> tuple[SnapshotBundle, int]:
    raw_data: Any = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw_data, dict):
        raise ValueError("manifest.json must contain a JSON object")

    schema_version = _require_int(raw_data, "schema_version")
    if schema_version != 1:
        raise ValueError(f"Unsupported manifest schema_version: {schema_version}")

    bundle_id = _require_str(raw_data, "bundle_id")
    source_id = _require_str(raw_data, "source_id")
    fetched_at = _parse_utc_datetime(raw_data.get("fetched_at"))

    raw_docs = raw_data.get("documents")
    if not isinstance(raw_docs, list) or not raw_docs:
        raise ValueError("manifest.documents must be a non-empty list")

    documents: list[SnapshotDoc] = []
    for raw_doc in raw_docs:
        if not isinstance(raw_doc, dict):
            raise ValueError("Each manifest document entry must be an object")

        raw_xhrs = raw_doc.get("captured_xhr", [])
        if not isinstance(raw_xhrs, list):
            raise ValueError("manifest document captured_xhr must be a list")

        xhrs: list[CapturedXHR] = []
        for raw_xhr in raw_xhrs:
            if not isinstance(raw_xhr, dict):
                raise ValueError("Each captured_xhr entry must be an object")
            xhrs.append(
                CapturedXHR(
                    url=_require_str(raw_xhr, "url"),
                    method=_require_str(raw_xhr, "method") if "method" in raw_xhr else "GET",
                    status_code=_require_int(raw_xhr, "status_code", minimum=100),
                    content_type=_require_str(raw_xhr, "content_type"),
                    body_sha256=_require_str(raw_xhr, "body_sha256"),
                    raw_bytes_path=_validate_relative_snapshot_path(
                        _require_str(raw_xhr, "raw_bytes_path")
                    ),
                )
            )

        documents.append(
            SnapshotDoc(
                url=_require_str(raw_doc, "url"),
                content_type=_require_str(raw_doc, "content_type"),
                status_code=_require_int(raw_doc, "status_code", minimum=100),
                sha256=_require_str(raw_doc, "sha256"),
                raw_bytes_path=_validate_relative_snapshot_path(
                    _require_str(raw_doc, "raw_bytes_path")
                ),
                captured_xhr=tuple(xhrs),
            )
        )

    if "max_records" in raw_data:
        max_records = _require_int(raw_data, "max_records", minimum=1)
    else:
        max_records = DEFAULT_MAX_RECORDS

    bundle = SnapshotBundle(
        bundle_id=bundle_id,
        source_id=source_id,
        fetched_at=fetched_at,
        documents=tuple(documents),
    )
    return bundle, max_records


def _validate_and_serialize_records(
    raw_output: object,
    *,
    max_records: int,
) -> tuple[str | None, str]:
    if inspect.iscoroutine(raw_output):
        raw_output.close()

    if not isinstance(raw_output, list):
        return (
            None,
            f"Extractor returned {type(raw_output).__name__}; expected list[dict[str, Any]]",
        )

    if len(raw_output) > max_records:
        return (
            None,
            f"Extracted {len(raw_output)} records, exceeding max_records ({max_records})",
        )

    for idx, item in enumerate(raw_output):
        if not isinstance(item, dict):
            return (
                None,
                f"Record at index {idx} has type {type(item).__name__}; expected dict",
            )
        for key in item:
            if not isinstance(key, str):
                return (
                    None,
                    f"Record at index {idx} contains non-string key of type {type(key).__name__}",
                )

    current_limit = sys.get_int_max_str_digits()
    if current_limit == 0 or current_limit > INT_MAX_STR_DIGITS:
        sys.set_int_max_str_digits(INT_MAX_STR_DIGITS)

    try:
        serialized = json.dumps(raw_output, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        return (
            None,
            f"Extractor output is not valid JSON: {type(exc).__name__}: {exc}",
        )

    return serialized, ""


def run_harness(in_dir: Path, out_dir: Path) -> int:
    """Execute ``<in_dir>/extractor.py`` against ``<in_dir>/manifest.json`` and write outputs."""
    err_stream = sys.stderr
    resolved_in_dir = in_dir.resolve()
    resolved_out_dir = out_dir.resolve()

    try:
        bundle, max_records = _load_manifest(resolved_in_dir / "manifest.json")
    except Exception:
        traceback.print_exc(file=err_stream)
        return EXIT_EXTRACTOR_ERROR

    reader = SnapshotReader(bundle=bundle, files_root=resolved_in_dir / "files")
    logs_path = resolved_out_dir / "logs.jsonl"
    output_path = resolved_out_dir / "output.json"

    with open(logs_path, "w", encoding="utf-8") as log_file:

        def _log(level: str, message: str) -> None:
            if not isinstance(level, str) or level not in _VALID_LOG_LEVELS:
                raise ValueError(
                    f"Invalid log level {level!r}; expected one of {sorted(_VALID_LOG_LEVELS)}"
                )
            if not isinstance(message, str):
                raise TypeError(f"Log message must be str, got {type(message).__name__}")
            entry = json.dumps({"level": level, "message": message}, ensure_ascii=False)
            log_file.write(entry + "\n")
            log_file.flush()

        extractor_file = resolved_in_dir / "extractor.py"
        if not extractor_file.is_file():
            print(f"Missing extractor file: {extractor_file}", file=err_stream)
            return EXIT_EXTRACTOR_ERROR

        sys.dont_write_bytecode = True
        in_dir_str = str(resolved_in_dir)
        if in_dir_str not in sys.path:
            sys.path.append(in_dir_str)

        try:
            import extractor  # type: ignore[import-not-found]

            extract_fn: Any = getattr(extractor, "extract", None)
            if extract_fn is None or not callable(extract_fn):
                raise AttributeError(
                    "extractor module must define a callable top-level `extract(reader, log)`"
                )
            raw_output: object = extract_fn(reader, _log)
        except SystemExit as exc:
            print(
                f"Extractor called sys.exit({exc.code!r}); refusing exit-code override",
                file=err_stream,
            )
            return EXIT_EXTRACTOR_ERROR
        except Exception:
            traceback.print_exc(file=err_stream)
            return EXIT_EXTRACTOR_ERROR

    serialized, err_detail = _validate_and_serialize_records(raw_output, max_records=max_records)
    if serialized is None:
        print(err_detail, file=err_stream)
        return EXIT_VALIDATION_ERROR

    if hasattr(signal, "SIGXFSZ"):
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)

    payload = serialized.encode("utf-8")
    try:
        with open(output_path, "wb") as out_file:
            out_file.write(payload)
            out_file.flush()
    except OSError as exc:
        if exc.errno == errno.EFBIG:
            print(
                f"Serialized output ({len(payload)} bytes) exceeded file size limit (EFBIG)",
                file=err_stream,
            )
            return EXIT_OVERSIZED_OUTPUT
        traceback.print_exc(file=err_stream)
        return EXIT_EXTRACTOR_ERROR

    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for the container-only sandbox harness."""
    parser = argparse.ArgumentParser(description="FarenAI container extractor harness")
    parser.add_argument("--in-dir", type=Path, default=Path("/in"))
    parser.add_argument("--out-dir", type=Path, default=Path("/out"))
    args = parser.parse_args(argv)
    return run_harness(args.in_dir, args.out_dir)


if __name__ == "__main__":
    raise SystemExit(main())
