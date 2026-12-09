"""Sandbox execution protocol, built-in runner, and ADR-001 §7 data contracts."""

from faren.sandbox.base import (
    DEFAULT_MAX_OUTPUT_BYTES,
    DEFAULT_MAX_RECORDS,
    DEFAULT_TIMEOUT_S,
    SandboxConfigurationError,
    SandboxLogEntry,
    SandboxLogLevel,
    SandboxRequest,
    SandboxRunner,
    SandboxRunResult,
    SandboxStatus,
    SnapshotBytesLoader,
    SnapshotReader,
)
from faren.sandbox.builtin_runner import (
    BUILTIN_ID_PATTERN,
    DEFAULT_MAX_STDERR_TAIL_CHARS,
    BuiltinExtractorFn,
    BuiltinExtractorRegistry,
    BuiltinExtractorRunner,
    BuiltinLogCallback,
    SnapshotReaderFactory,
)

__all__ = [
    "BUILTIN_ID_PATTERN",
    "DEFAULT_MAX_OUTPUT_BYTES",
    "DEFAULT_MAX_RECORDS",
    "DEFAULT_MAX_STDERR_TAIL_CHARS",
    "DEFAULT_TIMEOUT_S",
    "BuiltinExtractorFn",
    "BuiltinExtractorRegistry",
    "BuiltinExtractorRunner",
    "BuiltinLogCallback",
    "SandboxConfigurationError",
    "SandboxLogEntry",
    "SandboxLogLevel",
    "SandboxRequest",
    "SandboxRunResult",
    "SandboxRunner",
    "SandboxStatus",
    "SnapshotBytesLoader",
    "SnapshotReader",
    "SnapshotReaderFactory",
]
