"""Shared exception base types for Faren."""


class ModelCorrectableError(Exception):
    """Errors eligible for LLM self-correction feedback."""


__all__ = ["ModelCorrectableError"]
