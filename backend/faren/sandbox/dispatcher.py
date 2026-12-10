"""Extractor-kind routing SandboxRunner dispatching builtin and Docker code extractors."""

from __future__ import annotations

import inspect

from faren.sandbox.base import (
    SandboxConfigurationError,
    SandboxRequest,
    SandboxRunner,
    SandboxRunResult,
)
from faren.sandbox.builtin_runner import BuiltinExtractorRunner
from faren.sandbox.docker_runner import DockerSandboxRunner
from faren.sources.models import BuiltinExtractorRef, ExtractorCode


class DispatchingSandboxRunner:
    """``SandboxRunner`` routing ``BuiltinExtractorRef`` and ``ExtractorCode`` to isolated runners.

    - ``BuiltinExtractorRef`` -> ``builtin_runner`` (in-process closed registry)
    - ``ExtractorCode`` -> ``code_runner`` (hardened ``--network=none`` Docker sandbox)

    Raises ``SandboxConfigurationError`` on missing or mismatched runners.
    """

    def __init__(
        self,
        builtin_runner: SandboxRunner | None = None,
        code_runner: SandboxRunner | None = None,
    ) -> None:
        if builtin_runner is not None:
            if not isinstance(builtin_runner, SandboxRunner):
                raise SandboxConfigurationError(
                    "builtin_runner must implement SandboxRunner, "
                    f"got {type(builtin_runner).__name__}"
                )
            if isinstance(builtin_runner, DockerSandboxRunner):
                raise SandboxConfigurationError(
                    "DockerSandboxRunner cannot be configured as builtin_runner"
                )

        if code_runner is not None:
            if not isinstance(code_runner, SandboxRunner):
                raise SandboxConfigurationError(
                    f"code_runner must implement SandboxRunner, got {type(code_runner).__name__}"
                )
            if isinstance(code_runner, BuiltinExtractorRunner):
                raise SandboxConfigurationError(
                    "BuiltinExtractorRunner cannot be configured as code_runner"
                )

        self._builtin_runner = builtin_runner
        self._code_runner = code_runner

    @property
    def builtin_runner(self) -> SandboxRunner | None:
        """Return the configured runner for ``BuiltinExtractorRef`` requests."""
        return self._builtin_runner

    @property
    def code_runner(self) -> SandboxRunner | None:
        """Return the configured runner for ``ExtractorCode`` requests."""
        return self._code_runner

    async def run(self, request: SandboxRequest) -> SandboxRunResult:
        """Route a ``SandboxRequest`` to the runner matching its ``extractor`` discriminator."""
        if not isinstance(request, SandboxRequest):
            raise SandboxConfigurationError(
                f"request must be a SandboxRequest, got {type(request).__name__}"
            )

        extractor = request.extractor
        if isinstance(extractor, BuiltinExtractorRef):
            if self._builtin_runner is None:
                raise SandboxConfigurationError(
                    "No builtin sandbox runner configured for BuiltinExtractorRef "
                    f"(builtin_id={extractor.builtin_id!r}, run_id={request.run_id!r})"
                )
            return await self._builtin_runner.run(request)

        if isinstance(extractor, ExtractorCode):
            if self._code_runner is None:
                raise SandboxConfigurationError(
                    "No code sandbox runner configured for ExtractorCode "
                    f"(run_id={request.run_id!r})"
                )
            return await self._code_runner.run(request)

        raise SandboxConfigurationError(
            f"Unsupported extractor specification {type(extractor).__name__} "
            f"(run_id={request.run_id!r})"
        )

    async def close(self) -> None:
        """Close configured child runners, awaiting async ``close()`` hooks safely."""
        seen_ids: set[int] = set()
        errors: list[BaseException] = []
        for runner in (self._code_runner, self._builtin_runner):
            if runner is None or id(runner) in seen_ids:
                continue
            seen_ids.add(id(runner))
            close_fn = getattr(runner, "close", None)
            if not callable(close_fn):
                continue
            try:
                outcome = close_fn()
                if inspect.isawaitable(outcome):
                    await outcome
            except BaseException as exc:
                errors.append(exc)
        if errors:
            raise errors[0]


__all__ = ["DispatchingSandboxRunner"]
