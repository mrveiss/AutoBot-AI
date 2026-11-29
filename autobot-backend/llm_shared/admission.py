# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Priority admission to a model provider (#21917).

Replaces the bare per-provider ``asyncio.Semaphore`` (GH#16527) with one
ordered gate.  Waiters are admitted by priority class, then arrival order.
The last ``reserved`` slots are held back from non-interactive classes, so a
background job can never take the slot an interactive turn needs.

This module imports nothing from ``models`` so ``LLMRequest`` can carry the
:class:`AdmissionPriority` enum without an import cycle.
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
from contextlib import asynccontextmanager
from enum import IntEnum
from typing import Any, AsyncIterator, List, Tuple

from autobot_shared.env_utils import env_float_clamped, env_int_clamped

# Slots held back from non-interactive calls (never more than limit - 1).
BACKGROUND_RESERVED_SLOTS: int = env_int_clamped("LLM_BACKGROUND_RESERVED_SLOTS", 1, 0, 64)
# Seconds a background call may wait for admission (1-86400); NaN or non-positive falls back to the default.
BACKGROUND_ADMISSION_TIMEOUT_S: float = env_float_clamped(
    "LLM_BACKGROUND_ADMISSION_TIMEOUT_S", 300.0, 1.0, 86400.0, positive_finite=True
)
# ``LLMResponse.metadata`` key marking an error response as an admission timeout: the provider never saw the
# call, so it is neither a provider failure (breaker) nor a reason to fail over to another provider.
ADMISSION_TIMEOUT_KEY = "admission_timeout"


def is_admission_timeout(response: Any) -> bool:
    """True when the response is our own admission queue giving up (#21917).

    Retrying per chunk or per provider after this would multiply the queue wait, so callers drop instead.
    """
    return bool((getattr(response, "metadata", None) or {}).get(ADMISSION_TIMEOUT_KEY))


class AdmissionPriority(IntEnum):
    """Admission classes, lower value admitted first.  The default is INTERACTIVE."""

    INTERACTIVE = 0  # chat turns and tool approval: a user is waiting
    BACKGROUND = 10  # knowledge, memory and consolidation jobs: nobody is waiting


class AdmissionTimeout(asyncio.TimeoutError):
    """A non-interactive call waited longer than BACKGROUND_ADMISSION_TIMEOUT_S for a slot."""


class AdmissionGate:
    """Counting gate with priority-then-arrival ordering and reserved interactive capacity."""

    def __init__(self, limit: int, reserved: int | None = None) -> None:
        self.limit = max(1, limit)
        configured = BACKGROUND_RESERVED_SLOTS if reserved is None else reserved
        # At limit 1 there is nothing to reserve without starving background forever.
        self.reserved = max(0, min(configured, self.limit - 1))
        self._in_flight = 0
        self._seq = itertools.count()
        self._waiters: List[Tuple[int, int, asyncio.Future]] = []

    @property
    def available(self) -> int:
        """Free slots, ignoring the reservation."""
        return self.limit - self._in_flight

    @property
    def waiting(self) -> int:
        """Callers queued for a slot and still wanting one."""
        return sum(1 for _, _, fut in self._waiters if not fut.done())

    def _admissible(self, priority: int) -> bool:
        cap = self.limit if priority <= AdmissionPriority.INTERACTIVE else self.limit - self.reserved
        return self._in_flight < cap

    def _dispatch(self) -> None:
        """Admit waiters in order until the head cannot be admitted."""
        while self._waiters:
            priority, _, fut = self._waiters[0]
            if fut.done():  # cancelled while queued
                heapq.heappop(self._waiters)
            elif self._admissible(priority):
                heapq.heappop(self._waiters)
                self._in_flight += 1
                fut.set_result(None)
            else:
                return

    async def acquire(self, priority: int = AdmissionPriority.INTERACTIVE, timeout: float | None = None) -> None:
        """Wait for a slot.  Cancellation or timeout while queued leaves no slot held."""
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        heapq.heappush(self._waiters, (int(priority), next(self._seq), fut))
        self._dispatch()
        try:
            await asyncio.wait_for(fut, timeout)
        except (asyncio.CancelledError, asyncio.TimeoutError) as exc:
            self._abandon(fut)
            if isinstance(exc, asyncio.TimeoutError):
                raise AdmissionTimeout(f"no slot within {timeout}s at priority {int(priority)}") from exc
            raise

    def _abandon(self, fut: asyncio.Future) -> None:
        if fut.done() and not fut.cancelled():
            self._in_flight -= 1  # admitted in the same instant it gave up: hand the slot back
        else:
            fut.cancel()
        self._dispatch()

    def release(self) -> None:
        """Return a slot and admit the next waiter."""
        self._in_flight -= 1
        self._dispatch()

    @asynccontextmanager
    async def slot(self, priority: int = AdmissionPriority.INTERACTIVE) -> AsyncIterator[None]:
        """Hold a slot for the body; non-interactive waits are time-bounded."""
        bounded = priority > AdmissionPriority.INTERACTIVE
        await self.acquire(priority, BACKGROUND_ADMISSION_TIMEOUT_S if bounded else None)
        try:
            yield
        finally:
            self.release()


__all__ = [
    "ADMISSION_TIMEOUT_KEY",
    "AdmissionGate",
    "AdmissionTimeout",
    "AdmissionPriority",
    "is_admission_timeout",
]
