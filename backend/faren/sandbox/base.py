"""ADR-001 §7 SandboxRunner protocol and strict Pydantic v2 boundary contracts (C3)."""

from __future__ import annotations

import math
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from faren.sources.models import SnapshotBundle

DEFAULT_TIMEOUT_S: float = 30.0
DEFAULT_MAX_OUTPUT_BYTES: int = 10_485_760
DEFAULT_MAX_RECORDS: int = 10_000

SandboxStatus = Literal[
    "ok",
    "timeout",
    "oom_killed",
    "extractor_error",
    "validation_error",
    "oversized_output",
    "transport_error",
]
SandboxLogLevel = Literal["debug", "info", "warn", "error"]


def _require_non_blank(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty or whitespace-only")
    return value


def _reject_bool_and_non_finite(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Boolean value is not allowed for numeric field")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Numeric field must be finite")
    return value


class SandboxConfigurationError(Exception):
    """Raised when a SandboxRunner is misconfigured or refuses execution."""


class SandboxLogEntry(BaseModel):
    """Structured log line emitted during sandboxed extractor execution."""

    model_config = ConfigDict(extra="forbid")

    level: SandboxLogLevel
    message: str


class SandboxRequest(BaseModel):
    """Immutable input contract passed to a ``SandboxRunner`` implementation (ADR-001 §7)."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(..., min_length=1)
    extractor_code: str = Field(..., min_length=1)
    snapshot: SnapshotBundle
    timeout_s: float = Field(default=DEFAULT_TIMEOUT_S, gt=0.0, allow_inf_nan=False)
    max_output_bytes: int = Field(default=DEFAULT_MAX_OUTPUT_BYTES, ge=1)
    max_records: int = Field(default=DEFAULT_MAX_RECORDS, ge=1)

    @field_validator("run_id", "extractor_code")
    @classmethod
    def _validate_non_blank_strings(cls, value: str, info: ValidationInfo) -> str:
        return _require_non_blank(value, info.field_name or "field")

    @field_validator("timeout_s", "max_output_bytes", "max_records", mode="before")
    @classmethod
    def _validate_numeric_inputs(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


class SandboxRunResult(BaseModel):
    """Structured result emitted by a ``SandboxRunner`` implementation (ADR-001 §7, C3)."""

    model_config = ConfigDict(extra="forbid")

    status: SandboxStatus
    records: list[dict[str, Any]] = Field(default_factory=list)
    logs: list[SandboxLogEntry] = Field(default_factory=list)
    exit_code: int
    oom_killed: bool = False
    duration_s: float = Field(..., ge=0.0, allow_inf_nan=False)
    stderr_tail: str = ""

    @field_validator("exit_code", "duration_s", mode="before")
    @classmethod
    def _validate_numeric_inputs(cls, value: Any) -> Any:
        return _reject_bool_and_non_finite(value)


@runtime_checkable
class SandboxRunner(Protocol):
    """Pure stateless extractor execution boundary (ADR-001 §7)."""

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        """Execute an extractor against a snapshot bundle under strict resource bounds."""
        ...


__all__ = [
    "DEFAULT_MAX_OUTPUT_BYTES",
    "DEFAULT_MAX_RECORDS",
    "DEFAULT_TIMEOUT_S",
    "SandboxConfigurationError",
    "SandboxLogEntry",
    "SandboxLogLevel",
    "SandboxRequest",
    "SandboxRunResult",
    "SandboxRunner",
    "SandboxStatus",
]
