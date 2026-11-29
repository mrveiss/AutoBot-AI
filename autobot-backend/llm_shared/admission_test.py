# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Priority admission gate (#21917): interactive keeps a slot while background waits.

No test depends on wall-clock time: ordering is driven with ``asyncio.sleep(0)``
and the timeout path uses a zero timeout.
"""

from __future__ import annotations

import asyncio
import types

import pytest

from .admission import (
    ADMISSION_TIMEOUT_KEY,
    AdmissionGate,
    AdmissionPriority,
    AdmissionTimeout,
    is_admission_timeout,
)
from .models import LLMRequest

BG = AdmissionPriority.BACKGROUND
UI = AdmissionPriority.INTERACTIVE


async def _settle() -> None:
    for _ in range(3):
        await asyncio.sleep(0)


def test_default_priority_is_interactive_for_existing_callers():
    """#21917: a caller that sets nothing keeps today's behaviour."""
    assert LLMRequest(messages=[]).priority is AdmissionPriority.INTERACTIVE
    assert AdmissionPriority.INTERACTIVE < AdmissionPriority.BACKGROUND


async def test_interactive_admitted_while_background_saturates():
    gate = AdmissionGate(limit=3, reserved=1)
    await gate.acquire(BG)
    await gate.acquire(BG)  # N-1 background calls running
    extra_bg = asyncio.create_task(gate.acquire(BG))
    await _settle()
    assert not extra_bg.done()  # background waits: the last slot is reserved

    await asyncio.wait_for(gate.acquire(UI), 0)  # interactive is admitted at once
    assert gate.available == 0
    extra_bg.cancel()


async def test_background_queued_then_admitted_on_release():
    gate = AdmissionGate(limit=2, reserved=1)
    await gate.acquire(BG)
    waiter = asyncio.create_task(gate.acquire(BG))
    await _settle()
    assert not waiter.done()
    gate.release()
    await waiter
    assert gate.available == 1


async def test_priority_then_arrival_order():
    gate = AdmissionGate(limit=1, reserved=0)
    await gate.acquire(UI)
    order: list[str] = []

    async def take(name: str, priority: AdmissionPriority) -> None:
        await gate.acquire(priority)
        order.append(name)
        gate.release()

    tasks = [
        asyncio.create_task(take("bg1", BG)),
        asyncio.create_task(take("bg2", BG)),
        asyncio.create_task(take("ui", UI)),
    ]
    await _settle()
    gate.release()
    await asyncio.gather(*tasks)
    assert order == ["ui", "bg1", "bg2"]


async def test_reservation_never_starves_background_at_limit_one():
    gate = AdmissionGate(limit=1, reserved=1)
    assert gate.reserved == 0
    await asyncio.wait_for(gate.acquire(BG), 0)


async def test_background_wait_times_out_and_leaves_no_slot_held():
    gate = AdmissionGate(limit=2, reserved=1)
    await gate.acquire(BG)
    with pytest.raises(AdmissionTimeout):
        await gate.acquire(BG, timeout=0)
    gate.release()
    assert gate.available == 2
    await asyncio.wait_for(gate.acquire(BG), 0)


async def test_cancelled_waiter_does_not_block_later_waiters():
    gate = AdmissionGate(limit=2, reserved=1)
    await gate.acquire(BG)
    cancelled = asyncio.create_task(gate.acquire(BG))
    later = asyncio.create_task(gate.acquire(BG))
    await _settle()
    cancelled.cancel()
    gate.release()
    await later
    assert gate.available == 1


async def test_slot_releases_on_error():
    gate = AdmissionGate(limit=1, reserved=0)
    with pytest.raises(RuntimeError):
        async with gate.slot(UI):
            raise RuntimeError("provider failed")
    assert gate.available == 1


def test_is_admission_timeout_reads_marker():
    marked = types.SimpleNamespace(error="x", metadata={ADMISSION_TIMEOUT_KEY: True})
    assert is_admission_timeout(marked) is True
    assert is_admission_timeout(types.SimpleNamespace(error="x", metadata={})) is False
    assert is_admission_timeout(types.SimpleNamespace(error="x", metadata=None)) is False
