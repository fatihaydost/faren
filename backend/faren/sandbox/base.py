"""ADR-001 §7 SandboxRunner protocol and strict Pydantic v2 boundary contracts (C3)."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator

from faren.sources.models import (
    CapturedXHR,
    ExtractorSpec,
    SnapshotBundle,
    SnapshotDoc,
    validate_relative_snapshot_path,
)

DEFAULT_TIMEOUT_S: float = 30.0
DEFAULT_MAX_OUTPUT_BYTES: int = 10_485_760
DEFAULT_MAX_RECORDS: int = 10_000

SnapshotBytesLoader = Callable[[str], bytes]

SandboxStatus = Literal[
    "ok",
    "timeout",
    "oom_killed",
    "extractor_error",
    "validation_error",
    "oversized_output",
    "transport_error",
    "sandbox_unavailable",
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


class SnapshotReader:
    """Immutable read-only interface for accessing snapshot bundle raw bytes."""

    __slots__ = ("_bundle", "_bytes_loader")

    _bundle: SnapshotBundle
    _bytes_loader: SnapshotBytesLoader

    def __init__(
        self,
        bundle: SnapshotBundle,
        bytes_loader: SnapshotBytesLoader,
    ) -> None:
        if not isinstance(bundle, SnapshotBundle):
            raise TypeError(f"Expected SnapshotBundle, got {type(bundle).__name__}")
        if not callable(bytes_loader):
            raise TypeError("bytes_loader must be callable")
        object.__setattr__(self, "_bundle", bundle.model_copy(deep=True))
        object.__setattr__(self, "_bytes_loader", bytes_loader)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("SnapshotReader is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("SnapshotReader is immutable")

    def __repr__(self) -> str:
        return (
            f"SnapshotReader(bundle_id={self._bundle.bundle_id!r}, "
            f"source_id={self._bundle.source_id!r})"
        )

    @classmethod
    def from_mapping(
        cls,
        bundle: SnapshotBundle,
        files: Mapping[str, bytes],
    ) -> SnapshotReader:
        """Create a read-only ``SnapshotReader`` backed by an in-memory path-to-bytes map."""
        validated: dict[str, bytes] = {}
        for rel_path, content in files.items():
            normalized = validate_relative_snapshot_path(rel_path)
            if not isinstance(content, bytes):
                raise TypeError(
                    f"Snapshot file {rel_path!r} must map to bytes, got {type(content).__name__}"
                )
            validated[normalized] = content

        def _load(rel_path: str) -> bytes:
            try:
                return validated[rel_path]
            except KeyError as exc:
                raise FileNotFoundError(
                    f"Snapshot file {rel_path!r} was not found in snapshot mapping"
                ) from exc

        return cls(bundle=bundle, bytes_loader=_load)

    @property
    def bundle(self) -> SnapshotBundle:
        """Return the ``SnapshotBundle`` metadata associated with this reader."""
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
        return validate_relative_snapshot_path(rel_path)

    def read_bytes(self, doc_or_rel_path: SnapshotDoc | CapturedXHR | str) -> bytes:
        """Read raw bytes for a ``SnapshotDoc``, ``CapturedXHR``, or relative POSIX path."""
        rel_path = self._resolve_rel_path(doc_or_rel_path)
        data = self._bytes_loader(rel_path)
        if not isinstance(data, bytes):
            raise TypeError(
                f"SnapshotReader bytes_loader must return bytes, got {type(data).__name__}"
            )
        return data

    def read_text(
        self,
        doc_or_rel_path: SnapshotDoc | CapturedXHR | str,
        encoding: str = "utf-8",
    ) -> str:
        """Read and decode text for a ``SnapshotDoc``, ``CapturedXHR``, or relative POSIX path."""
        return self.read_bytes(doc_or_rel_path).decode(encoding)


class SandboxRequest(BaseModel):
    """Immutable input contract passed to a ``SandboxRunner`` implementation (ADR-001 §7)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str = Field(..., min_length=1)
    extractor: ExtractorSpec
    snapshot: SnapshotBundle
    timeout_s: float = Field(default=DEFAULT_TIMEOUT_S, gt=0.0, allow_inf_nan=False)
    max_output_bytes: int = Field(default=DEFAULT_MAX_OUTPUT_BYTES, ge=1)
    max_records: int = Field(default=DEFAULT_MAX_RECORDS, ge=1)

    @field_validator("run_id")
    @classmethod
    def _validate_run_id(cls, value: str) -> str:
        return _require_non_blank(value, "run_id")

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
    "SnapshotBytesLoader",
    "SnapshotReader",
]
