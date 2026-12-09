"""Deterministic in-memory FakeLLM transport for L1 tests (zero network / zero SDK imports)."""

from __future__ import annotations

import asyncio
import copy
import inspect
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict

from faren.llm.models import ModelTarget, ProviderKind
from faren.llm.router import RawLLMOutcome


class FakeInvocation(BaseModel):
    """Immutable audit record of a single ``FakeLLM.invoke`` call."""

    model_config = ConfigDict(extra="forbid")

    target_name: str
    provider: ProviderKind
    model: str
    messages: list[dict[str, str]]
    max_tokens: int
    temperature: float
    timeout_s: float
    response_format: dict[str, Any] | None = None


type FakeStepHandler = Callable[[FakeInvocation], RawLLMOutcome | Awaitable[RawLLMOutcome]]


@dataclass(slots=True)
class FakeScriptedStep:
    """Scripted outcome or exception with optional event-gated synchronization and clock hook."""

    result: RawLLMOutcome | Exception
    started_event: asyncio.Event | None = None
    release_event: asyncio.Event | None = None
    on_invoke: Callable[[FakeInvocation], None] | None = None


type FakeStep = RawLLMOutcome | Exception | FakeScriptedStep | FakeStepHandler


class FakeLLM:
    """Deterministic scripted ``LLMTransport`` for offline unit and concurrency testing."""

    def __init__(
        self,
        responses: Mapping[str, Sequence[FakeStep]] | None = None,
        *,
        default_responses: Sequence[FakeStep] | None = None,
    ) -> None:
        self._queues: dict[str, deque[FakeStep]] = {
            target_name: deque(steps) for target_name, steps in (responses or {}).items()
        }
        self._default_queue: deque[FakeStep] = deque(default_responses or ())
        self._invocations: list[FakeInvocation] = []

    def enqueue(self, target_name: str, *steps: FakeStep) -> None:
        """Append one or more scripted steps to ``target_name``'s FIFO queue."""
        queue = self._queues.setdefault(target_name, deque())
        queue.extend(steps)

    @property
    def invocations(self) -> list[FakeInvocation]:
        """Return a snapshot list of all recorded invocations in call order."""
        return list(self._invocations)

    @property
    def call_count(self) -> int:
        """Return total number of recorded transport invocations."""
        return len(self._invocations)

    def invocations_for(self, target_name: str) -> list[FakeInvocation]:
        """Return recorded invocations addressed to ``target_name``."""
        return [inv for inv in self._invocations if inv.target_name == target_name]

    def _pop_step(self, target_name: str) -> FakeStep:
        queue = self._queues.get(target_name)
        if queue:
            return queue.popleft()
        if self._default_queue:
            return self._default_queue.popleft()
        raise RuntimeError(f"FakeLLM has no scripted response remaining for target {target_name!r}")

    async def invoke(
        self,
        target: ModelTarget,
        messages: list[dict[str, str]],
        *,
        max_tokens: int,
        temperature: float,
        timeout_s: float,
        response_format: dict[str, Any] | None,
    ) -> RawLLMOutcome:
        """Record the invocation and replay the next scripted step for ``target.name``."""
        invocation = FakeInvocation(
            target_name=target.name,
            provider=target.provider,
            model=target.model,
            messages=[dict(msg) for msg in messages],
            max_tokens=max_tokens,
            temperature=temperature,
            timeout_s=timeout_s,
            response_format=copy.deepcopy(response_format),
        )
        self._invocations.append(invocation)

        step = self._pop_step(target.name)

        if isinstance(step, FakeScriptedStep):
            if step.started_event is not None:
                step.started_event.set()
            if step.release_event is not None:
                await step.release_event.wait()
            if step.on_invoke is not None:
                step.on_invoke(invocation)
            if isinstance(step.result, Exception):
                raise step.result
            return step.result

        if isinstance(step, Exception):
            raise step

        if isinstance(step, RawLLMOutcome):
            return step

        outcome_or_awaitable = step(invocation)
        if inspect.isawaitable(outcome_or_awaitable):
            return await outcome_or_awaitable
        return outcome_or_awaitable


__all__ = [
    "FakeInvocation",
    "FakeLLM",
    "FakeScriptedStep",
    "FakeStep",
    "FakeStepHandler",
]
