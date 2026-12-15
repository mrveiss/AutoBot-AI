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
