"""M1 test guard proving zero LLM attribute access, indexing, or invocation occurs."""

from __future__ import annotations

from typing import Any, NoReturn

FORBIDDEN_LLM_ERROR_MESSAGE: str = "LLM invocation is forbidden in M1"


class ForbiddenLLM:
    """Poison-pill stand-in injected in M1 pipelines to fail loudly on any LLM access."""

    __slots__ = ()

    def __call__(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise AssertionError(FORBIDDEN_LLM_ERROR_MESSAGE)

    def __getattr__(self, name: str) -> NoReturn:
        raise AssertionError(FORBIDDEN_LLM_ERROR_MESSAGE)

    def __getitem__(self, key: Any) -> NoReturn:
        raise AssertionError(FORBIDDEN_LLM_ERROR_MESSAGE)

    def __repr__(self) -> str:
        return "ForbiddenLLM()"


__all__ = [
    "FORBIDDEN_LLM_ERROR_MESSAGE",
    "ForbiddenLLM",
]
