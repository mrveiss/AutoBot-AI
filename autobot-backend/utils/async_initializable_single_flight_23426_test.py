# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23426: ``AsyncInitializable.initialize`` is single-flight and cancellation-safe for every subclass.

Before: a cancelled caller released the lock mid-build and the next caller started the whole build again.
"""

import asyncio

import pytest

from utils.async_initializable import AsyncInitializable


class _Slow(AsyncInitializable):
    def __init__(self, outcomes=None):
        super().__init__(component_name="slow_23426")
        self.starts = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.outcomes = outcomes

    async def _initialize_impl(self) -> bool:
        self.starts += 1
        self.started.set()
        await self.release.wait()
        if self.outcomes is not None:
            return self.outcomes.pop(0)
        return True


@pytest.mark.asyncio
async def test_a_cancelled_first_caller_does_not_cause_a_second_build():
    comp = _Slow()
    first = asyncio.ensure_future(comp.initialize())
    await comp.started.wait()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    second = asyncio.ensure_future(comp.initialize())
    await asyncio.sleep(0)  # one loop turn: lets the second caller reach the in-flight build
    comp.release.set()
    assert await second is True
    assert comp.starts == 1, "the abandoned build must be the one that finishes"
    assert comp.is_initialized


@pytest.mark.asyncio
async def test_repeated_wait_for_timeouts_start_the_build_once():
    comp = _Slow()
    for _ in range(3):
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(comp.initialize(), timeout=0.01)
    comp.release.set()
    assert await comp.initialize() is True
    assert comp.starts == 1


@pytest.mark.asyncio
async def test_concurrent_callers_share_one_build():
    comp = _Slow()
    callers = [asyncio.ensure_future(comp.initialize()) for _ in range(10)]
    await comp.started.wait()
    await asyncio.sleep(0)  # one loop turn: lets the other nine callers reach the in-flight build
    comp.release.set()
    assert await asyncio.gather(*callers) == [True] * 10
    assert comp.starts == 1


@pytest.mark.asyncio
async def test_a_failed_build_is_retried_by_the_next_call():
    comp = _Slow(outcomes=[False, True])
    comp.release.set()
    assert await comp.initialize() is False
    assert await comp.initialize() is True
    assert comp.starts == 2
