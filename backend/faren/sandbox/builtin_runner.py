"""Closed-registry SandboxRunner for trusted synchronous built-in extractors.

Built-in extractors are statically registered in Python code under validated
``builtin_id`` keys and consume a read-only ``SnapshotReader``. This module NEVER
performs dynamic imports, code parsing, or arbitrary code execution.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import inspect
import json
import re
import threading
import time
import traceback
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, cast

from faren.sandbox.base import (
    SandboxConfigurationError,
    SandboxLogEntry,
    SandboxLogLevel,
    SandboxRequest,
    SandboxRunResult,
    SandboxStatus,
    SnapshotReader,
)
from faren.sources.models import BuiltinExtractorRef, SnapshotBundle

BUILTIN_ID_PATTERN: str = r"^[a-z][a-z0-9_-]{0,63}$"
DEFAULT_MAX_STDERR_TAIL_CHARS: int = 4_096
DEFAULT_MAX_WORKERS: int = 4

_BUILTIN_ID_FULLMATCH_PATTERN: str = r"[a-z][a-z0-9_-]{0,63}"
_TIMEOUT_EXIT_CODE: int = 137

BuiltinLogCallback = Callable[[SandboxLogLevel, str], None]
BuiltinExtractorFn = Callable[[SnapshotReader, BuiltinLogCallback], list[dict[str, Any]]]
SnapshotReaderFactory = Callable[[SnapshotBundle], SnapshotReader]


@dataclass(frozen=True, slots=True)
class _SyncOutcome:
    """Internal result container distinguishing extractor exceptions from sandbox timeouts."""

    raw_output: object
    error_tb: str | None


def _validate_builtin_id(builtin_id: str) -> str:
    if (
        not isinstance(builtin_id, str)
        or re.fullmatch(_BUILTIN_ID_FULLMATCH_PATTERN, builtin_id, re.ASCII) is None
    ):
        raise SandboxConfigurationError(
            f"builtin_id {builtin_id!r} must match {BUILTIN_ID_PATTERN}"
        )
    return builtin_id


def _is_async_callable(fn: object) -> bool:
    target: object = fn
    while isinstance(target, functools.partial):
        target = target.func
    return inspect.iscoroutinefunction(target) or inspect.iscoroutinefunction(type(target).__call__)


def _truncate_tail(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[-max_chars:]


def _validate_and_serialize_records(
    raw_output: object,
    *,
    max_output_bytes: int,
    max_records: int,
) -> tuple[list[dict[str, Any]] | None, SandboxStatus | None, str]:
    if not isinstance(raw_output, list):
        return (
            None,
            "validation_error",
            f"Extractor returned {type(raw_output).__name__}; expected list[dict[str, Any]]",
        )

    for idx, item in enumerate(raw_output):
        if not isinstance(item, dict):
            return (
                None,
                "validation_error",
                f"Record at index {idx} has type {type(item).__name__}; expected dict",
            )
        for key in item:
            if not isinstance(key, str):
                return (
                    None,
                    "validation_error",
                    f"Record at index {idx} contains non-string key of type {type(key).__name__}",
                )

    try:
        serialized = json.dumps(raw_output, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        return (
            None,
            "validation_error",
            f"Extractor output is not valid JSON: {type(exc).__name__}: {exc}",
        )

    encoded_bytes = len(serialized.encode("utf-8"))
    if encoded_bytes > max_output_bytes:
        return (
            None,
            "oversized_output",
            f"Serialized output ({encoded_bytes} bytes) exceeds "
            f"max_output_bytes ({max_output_bytes})",
        )

    if len(raw_output) > max_records:
        return (
            None,
            "validation_error",
            f"Extracted {len(raw_output)} records, exceeding max_records ({max_records})",
        )

    try:
        isolated_records: Any = json.loads(serialized)
    except (ValueError, RecursionError) as exc:
        return (
            None,
            "validation_error",
            f"Failed to parse serialized JSON output: {type(exc).__name__}: {exc}",
        )

    return cast(list[dict[str, Any]], isolated_records), None, ""


class BuiltinExtractorRegistry:
    """Closed static in-code registry mapping validated ``builtin_id`` keys to callables."""

    def __init__(
        self,
        initial: Mapping[str, BuiltinExtractorFn] | None = None,
    ) -> None:
        self._extractors: dict[str, BuiltinExtractorFn] = {}
        if initial is not None:
            if not isinstance(initial, Mapping):
                raise SandboxConfigurationError(
                    "initial built-in extractors must be a mapping or None"
                )
            for builtin_id, fn in initial.items():
                self.register(builtin_id, fn)

    def register(
        self,
        builtin_id: str,
        fn: BuiltinExtractorFn,
        *,
        replace: bool = False,
    ) -> None:
        """Register a trusted synchronous built-in extractor under a validated ``builtin_id``."""
        _validate_builtin_id(builtin_id)
        if not callable(fn):
            raise SandboxConfigurationError(
                f"Built-in extractor for {builtin_id!r} must be callable"
            )
        if _is_async_callable(fn):
            raise SandboxConfigurationError(
                f"Built-in extractor for {builtin_id!r} must be synchronous, not async"
            )
        if not isinstance(replace, bool):
            raise SandboxConfigurationError("replace must be a bool")
        if builtin_id in self._extractors and not replace:
            raise SandboxConfigurationError(
                f"Built-in extractor {builtin_id!r} is already registered "
                "(pass replace=True to overwrite explicitly)"
            )
        self._extractors[builtin_id] = fn

    def get(self, builtin_id: str) -> BuiltinExtractorFn | None:
        """Look up a registered built-in extractor callable, or return ``None`` if absent."""
        if not isinstance(builtin_id, str):
            return None
        return self._extractors.get(builtin_id)

    def builtin_ids(self) -> frozenset[str]:
        """Return an immutable snapshot of all registered ``builtin_id`` keys."""
        return frozenset(self._extractors)

    def __contains__(self, builtin_id: object) -> bool:
        return isinstance(builtin_id, str) and builtin_id in self._extractors

    def __len__(self) -> int:
        return len(self._extractors)


class BuiltinExtractorRunner:
    """``SandboxRunner`` executing statically registered in-code built-in extractors.

    Accepts strictly ``BuiltinExtractorRef`` requests and resolves ``builtin_id`` exclusively
    from its closed ``BuiltinExtractorRegistry``. ``ExtractorCode`` and unregistered IDs raise
    ``SandboxConfigurationError``.
    """

    def __init__(
        self,
        registry: BuiltinExtractorRegistry,
        reader_factory: SnapshotReaderFactory,
        *,
        max_stderr_tail_chars: int = DEFAULT_MAX_STDERR_TAIL_CHARS,
        max_workers: int = DEFAULT_MAX_WORKERS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if not isinstance(registry, BuiltinExtractorRegistry):
            raise SandboxConfigurationError(
                f"registry must be a BuiltinExtractorRegistry, got {type(registry).__name__}"
            )
        if not callable(reader_factory):
            raise SandboxConfigurationError("reader_factory must be callable")
        if (
            isinstance(max_stderr_tail_chars, bool)
            or not isinstance(max_stderr_tail_chars, int)
            or max_stderr_tail_chars < 1
        ):
            raise SandboxConfigurationError("max_stderr_tail_chars must be a positive integer")
        if isinstance(max_workers, bool) or not isinstance(max_workers, int) or max_workers < 1:
            raise SandboxConfigurationError("max_workers must be a positive integer")
        if clock is not None and not callable(clock):
            raise SandboxConfigurationError("clock must be callable or None")

        self._registry = registry
        self._reader_factory = reader_factory
        self._max_stderr_tail_chars = max_stderr_tail_chars
        self._clock: Callable[[], float] = clock if clock is not None else time.perf_counter
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="faren-builtin",
        )
        self._closed = False

    def close(self, *, wait: bool = False) -> None:
        """Shut down the dedicated built-in extractor thread pool idempotently."""
        if self._closed:
            return
        self._closed = True
        self._executor.shutdown(wait=wait, cancel_futures=not wait)

    def __del__(self) -> None:
        executor = getattr(self, "_executor", None)
        if executor is not None and not getattr(self, "_closed", True):
            with suppress(Exception):
                executor.shutdown(wait=False, cancel_futures=True)

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        """Execute a registered built-in extractor against a read-only ``SnapshotReader``."""
        if not isinstance(request.extractor, BuiltinExtractorRef):
            raise SandboxConfigurationError(
                "BuiltinExtractorRunner only supports BuiltinExtractorRef requests; "
                f"got {request.extractor.kind!r} (run_id={request.run_id!r})"
            )

        builtin_id = request.extractor.builtin_id
        fn = self._registry.get(builtin_id)
        if fn is None:
            raise SandboxConfigurationError(
                f"Unknown built-in extractor {builtin_id!r} (run_id={request.run_id!r}); "
                "only statically registered built-in extractors are allowed"
            )

        isolated_snapshot = request.snapshot.model_copy(deep=True)
        reader = self._reader_factory(isolated_snapshot)
        if not isinstance(reader, SnapshotReader):
            raise SandboxConfigurationError(
                f"reader_factory must return SnapshotReader, got {type(reader).__name__}"
            )

        start = self._clock()
        logs_lock = threading.Lock()
        logs: list[SandboxLogEntry] = []
        accepting_logs = True

        def _log(level: SandboxLogLevel, message: str) -> None:
            with logs_lock:
                if not accepting_logs:
                    return
                logs.append(SandboxLogEntry(level=level, message=message))

        def _close_and_snapshot_logs() -> list[SandboxLogEntry]:
            nonlocal accepting_logs
            with logs_lock:
                accepting_logs = False
                return list(logs)

        def _run_sync() -> _SyncOutcome:
            try:
                raw = fn(reader, _log)
            except Exception:
                tb = traceback.format_exc()
                with logs_lock:
                    if not accepting_logs:
                        return _SyncOutcome(raw_output=None, error_tb=None)
                return _SyncOutcome(raw_output=None, error_tb=tb)

            with logs_lock:
                if not accepting_logs:
                    if inspect.iscoroutine(raw):
                        raw.close()
                    return _SyncOutcome(raw_output=None, error_tb=None)
            return _SyncOutcome(raw_output=raw, error_tb=None)

        loop = asyncio.get_running_loop()
        ctx = contextvars.copy_context()
        try:
            outcome = await asyncio.wait_for(
                loop.run_in_executor(self._executor, ctx.run, _run_sync),
                timeout=request.timeout_s,
            )
        except TimeoutError:
            captured_logs = _close_and_snapshot_logs()
            duration_s = max(0.0, self._clock() - start)
            return SandboxRunResult(
                status="timeout",
                records=[],
                logs=captured_logs,
                exit_code=_TIMEOUT_EXIT_CODE,
                oom_killed=False,
                duration_s=duration_s,
                stderr_tail=_truncate_tail(
                    f"Sandbox execution timed out after {request.timeout_s}s",
                    self._max_stderr_tail_chars,
                ),
            )
        except BaseException:
            _close_and_snapshot_logs()
            raise

        captured_logs = _close_and_snapshot_logs()
        duration_s = max(0.0, self._clock() - start)

        if outcome.error_tb is not None:
            return SandboxRunResult(
                status="extractor_error",
                records=[],
                logs=captured_logs,
                exit_code=1,
                oom_killed=False,
                duration_s=duration_s,
                stderr_tail=_truncate_tail(outcome.error_tb, self._max_stderr_tail_chars),
            )

        if inspect.iscoroutine(outcome.raw_output):
            outcome.raw_output.close()

        validated_records, err_status, err_detail = _validate_and_serialize_records(
            outcome.raw_output,
            max_output_bytes=request.max_output_bytes,
            max_records=request.max_records,
        )
        if err_status is not None or validated_records is None:
            return SandboxRunResult(
                status=err_status or "validation_error",
                records=[],
                logs=captured_logs,
                exit_code=0,
                oom_killed=False,
                duration_s=duration_s,
                stderr_tail=_truncate_tail(err_detail, self._max_stderr_tail_chars),
            )

        return SandboxRunResult(
            status="ok",
            records=validated_records,
            logs=captured_logs,
            exit_code=0,
            oom_killed=False,
            duration_s=duration_s,
            stderr_tail="",
        )


__all__ = [
    "BUILTIN_ID_PATTERN",
    "DEFAULT_MAX_STDERR_TAIL_CHARS",
    "DEFAULT_MAX_WORKERS",
    "BuiltinExtractorFn",
    "BuiltinExtractorRegistry",
    "BuiltinExtractorRunner",
    "BuiltinLogCallback",
    "SnapshotReaderFactory",
]
