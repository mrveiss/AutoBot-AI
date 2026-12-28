# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The lifespan shutdown cancels every background task before awaiting any, and a dead task never aborts it."""

from __future__ import annotations

import asyncio

import pytest

from services.background_tasks import cancel_and_wait


async def _forever() -> None:
    await asyncio.Event().wait()


async def _dies() -> None:
    raise RuntimeError("boom")


@pytest.mark.asyncio
async def test_every_task_is_cancelled_before_any_is_awaited_and_a_failed_one_is_only_logged(caplog) -> None:
    dead = asyncio.create_task(_dies())
    await asyncio.sleep(0)  # let it die before the shutdown starts
    first, last = asyncio.create_task(_forever()), asyncio.create_task(_forever())

    with caplog.at_level("INFO"):
        await cancel_and_wait((dead, "dead stopped"), (first, "first stopped"), (last, "last stopped"))

    assert first.cancelled() and last.cancelled()
    assert "first stopped" in caplog.text and "last stopped" in caplog.text
    assert "Background task failed before shutdown: dead stopped" in caplog.text


@pytest.mark.asyncio
async def test_the_later_tasks_are_cancelled_before_the_first_one_finishes_unwinding() -> None:
    order: list[str] = []
    release = asyncio.Event()

    async def _slow_to_stop() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            order.append("first unwinding")
            await release.wait()  # still unwinding: a per-task cancel would not have reached the second yet
            order.append("first released")  # missing if a timeout had to interrupt the wait instead

    async def _second() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            order.append("second cancelled")
            release.set()

    first, second = asyncio.create_task(_slow_to_stop()), asyncio.create_task(_second())
    await asyncio.sleep(0)
    # Per-task cancel-then-await would block on the first until the bound interrupts it: "first released" is then
    # never recorded, so the regression fails rather than passing after a stall.
    await asyncio.wait_for(cancel_and_wait((first, "first stopped"), (second, "second stopped")), timeout=5)

    assert order == ["first unwinding", "second cancelled", "first released"]
    assert first.cancelled() and second.cancelled()
