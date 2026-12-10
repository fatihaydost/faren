"""Sandbox execution protocol, built-in/Docker/dispatching runners, and ADR-001 §7 contracts."""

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
from faren.sandbox.dispatcher import DispatchingSandboxRunner
from faren.sandbox.docker_config import (
    FAREN_DOCKER_BIN_ENV,
    DockerSandboxConfig,
    build_docker_argv,
)
from faren.sandbox.docker_runner import (
    DEFAULT_MAX_CONCURRENT_SANDBOXES,
    DockerSandboxRunner,
    ReapReport,
)

__all__ = [
    "BUILTIN_ID_PATTERN",
    "DEFAULT_MAX_CONCURRENT_SANDBOXES",
    "DEFAULT_MAX_OUTPUT_BYTES",
    "DEFAULT_MAX_RECORDS",
    "DEFAULT_MAX_STDERR_TAIL_CHARS",
    "DEFAULT_TIMEOUT_S",
    "FAREN_DOCKER_BIN_ENV",
    "BuiltinExtractorFn",
    "BuiltinExtractorRegistry",
    "BuiltinExtractorRunner",
    "BuiltinLogCallback",
    "DispatchingSandboxRunner",
    "DockerSandboxConfig",
    "DockerSandboxRunner",
    "ReapReport",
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
    "build_docker_argv",
]
