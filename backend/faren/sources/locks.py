"""Shared per-source asyncio.Lock registry (breaks Repairer <-> Orchestrator cycle, p5)."""

from __future__ import annotations

import asyncio
import weakref


class SourceLockRegistry:
    """Weak-referenced per-source ``asyncio.Lock`` registry shared across services.

    Interactive callers (/run, /replay, /rebaseline, /re-explore, /repair) MUST still check
    ``lock.locked()`` synchronously before ``async with lock:`` so overlapping user triggers
    fail fast with ``409 Conflict``. Background Repairer final commits briefly acquire the
    same lock so commits never overlap an interactive DB transaction.
    """

    def __init__(self) -> None:
        self._locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()

    def get(self, source_id: str) -> asyncio.Lock:
        """Return the shared ``asyncio.Lock`` for ``source_id``."""
        lock = self._locks.get(source_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[source_id] = lock
        return lock


__all__ = ["SourceLockRegistry"]
