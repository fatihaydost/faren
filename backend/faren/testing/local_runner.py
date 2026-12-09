"""Isolated L1 unit-test SandboxRunner backed strictly by pre-registered callables.

Segregated outside ``faren.sandbox`` (C3, ADR-002 R6). This runner NEVER parses,
compiles, or executes arbitrary Python code strings.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import time
import traceback
from collections.abc import Callable, Mapping
from typing import Any, cast

from faren.sandbox.base import (
    SandboxConfigurationError,
    SandboxLogEntry,
    SandboxLogLevel,
    SandboxRequest,
    SandboxRunResult,
    SandboxStatus,
)
from faren.sources.models import SnapshotBundle

DEFAULT_MAX_STDERR_TAIL_CHARS: int = 4_096
_TIMEOUT_EXIT_CODE: int = 137

LogCallback = Callable[[SandboxLogLevel, str], None]
LocalExtractorCallable = (
    Callable[[SnapshotBundle], object] | Callable[[SnapshotBundle, LogCallback], object]
)


class _ExtractorExecutionError(Exception):
    """Internal wrapper distinguishing callable failures from sandbox timeout."""

    def __init__(self, tb_text: str) -> None:
        super().__init__(tb_text)
        self.tb_text = tb_text


def _truncate_tail(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[-max_chars:]


def _accepts_log_callback(fn: LocalExtractorCallable) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False

    positional_count = sum(
        1
        for param in sig.parameters.values()
        if param.kind
        in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        )
    )
    return positional_count >= 2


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


class LocalTestRunner:
    """Deterministic L1 test double implementing ``SandboxRunner`` via a callable registry.

    Maps exact ``request.extractor_code`` strings to pre-registered Python test callables.
    Unregistered code strings always raise ``SandboxConfigurationError`` — arbitrary code
    is never dynamically evaluated.
    """

    def __init__(
        self,
        registry: Mapping[str, LocalExtractorCallable] | None = None,
        *,
        max_stderr_tail_chars: int = DEFAULT_MAX_STDERR_TAIL_CHARS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if (
            isinstance(max_stderr_tail_chars, bool)
            or not isinstance(max_stderr_tail_chars, int)
            or max_stderr_tail_chars < 1
        ):
            raise SandboxConfigurationError("max_stderr_tail_chars must be a positive integer")

        self._max_stderr_tail_chars = max_stderr_tail_chars
        self._clock: Callable[[], float] = clock if clock is not None else time.perf_counter
        self._registry: dict[str, LocalExtractorCallable] = {}

        if registry is not None:
            for code, fn in registry.items():
                self.register(code, fn)

    def register(self, extractor_code: str, fn: LocalExtractorCallable) -> None:
        """Register a hand-authored test callable keyed by exact ``extractor_code``."""
        if not isinstance(extractor_code, str) or not extractor_code.strip():
            raise SandboxConfigurationError(
                "extractor_code key must not be empty or whitespace-only"
            )
        if not callable(fn):
            raise SandboxConfigurationError("Registered extractor must be callable")
        self._registry[extractor_code] = fn

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        """Execute the registered callable for ``request.extractor_code`` under sandbox bounds."""
        fn = self._registry.get(request.extractor_code)
        if fn is None:
            raise SandboxConfigurationError(
                f"No test callable registered in LocalTestRunner for extractor_code "
                f"(run_id={request.run_id!r}); dynamic code execution is forbidden"
            )

        start = self._clock()
        isolated_snapshot = request.snapshot.model_copy(deep=True)
        logs: list[SandboxLogEntry] = []

        def _log(level: SandboxLogLevel, message: str) -> None:
            logs.append(SandboxLogEntry(level=level, message=message))

        accepts_log = _accepts_log_callback(fn)

        async def _invoke() -> object:
            try:
                if accepts_log:
                    raw = cast(Callable[[SnapshotBundle, LogCallback], object], fn)(
                        isolated_snapshot, _log
                    )
                else:
                    raw = cast(Callable[[SnapshotBundle], object], fn)(isolated_snapshot)
                if inspect.isawaitable(raw):
                    return await raw
                return raw
            except Exception as exc:
                raise _ExtractorExecutionError(traceback.format_exc()) from exc

        try:
            raw_output = await asyncio.wait_for(_invoke(), timeout=request.timeout_s)
        except TimeoutError:
            duration_s = max(0.0, self._clock() - start)
            return SandboxRunResult(
                status="timeout",
                records=[],
                logs=logs,
                exit_code=_TIMEOUT_EXIT_CODE,
                oom_killed=False,
                duration_s=duration_s,
                stderr_tail=_truncate_tail(
                    f"Sandbox execution timed out after {request.timeout_s}s",
                    self._max_stderr_tail_chars,
                ),
            )
        except _ExtractorExecutionError as err:
            duration_s = max(0.0, self._clock() - start)
            return SandboxRunResult(
                status="extractor_error",
                records=[],
                logs=logs,
                exit_code=1,
                oom_killed=False,
                duration_s=duration_s,
                stderr_tail=_truncate_tail(err.tb_text, self._max_stderr_tail_chars),
            )

        duration_s = max(0.0, self._clock() - start)
        validated_records, err_status, err_detail = _validate_and_serialize_records(
            raw_output,
            max_output_bytes=request.max_output_bytes,
            max_records=request.max_records,
        )
        if err_status is not None or validated_records is None:
            return SandboxRunResult(
                status=err_status or "validation_error",
                records=[],
                logs=logs,
                exit_code=0,
                oom_killed=False,
                duration_s=duration_s,
                stderr_tail=_truncate_tail(err_detail, self._max_stderr_tail_chars),
            )

        return SandboxRunResult(
            status="ok",
            records=validated_records,
            logs=logs,
            exit_code=0,
            oom_killed=False,
            duration_s=duration_s,
            stderr_tail="",
        )


__all__ = [
    "DEFAULT_MAX_STDERR_TAIL_CHARS",
    "LocalExtractorCallable",
    "LocalTestRunner",
    "LogCallback",
]
