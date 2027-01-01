# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Concurrent NPU availability misses share one check (#22597)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import api.codebase_analytics.npu_embeddings as npu
import services.npu_client as npu_client


@pytest.fixture
def held_check(monkeypatch):
    """The worker health check held open: its count, the gate, and the error it then raises."""
    state = SimpleNamespace(checks=0, gate=asyncio.Event(), error=None)

    async def _is_available(force_check: bool = False) -> bool:
        state.checks += 1
        await state.gate.wait()
        if state.error:
            raise state.error
        return True

    state.client = SimpleNamespace(is_available=_is_available)
    monkeypatch.setattr(npu_client, "get_npu_client", lambda: state.client)
    for name in ("_npu_client_cache", "_npu_available_cache"):
        monkeypatch.setattr(npu, name, None)
    return state


async def _two_callers() -> list[asyncio.Task]:
    tasks = [asyncio.ensure_future(npu._get_npu_client_cached()) for _ in range(2)]
    for _ in range(3):
        await asyncio.sleep(0)
    return tasks


@pytest.mark.asyncio
async def test_concurrent_callers_share_one_check(held_check):
    callers = await _two_callers()
    held_check.gate.set()
    assert await asyncio.wait_for(asyncio.gather(*callers), 5) == [(held_check.client, True)] * 2
    assert held_check.checks == 1


@pytest.mark.asyncio
async def test_a_cancelled_caller_leaves_the_check_to_the_others(held_check):
    first, second = await _two_callers()
    first.cancel()
    held_check.gate.set()
    assert await asyncio.wait_for(second, 5) == (held_check.client, True)
    assert first.cancelled() and held_check.checks == 1


@pytest.mark.asyncio
async def test_a_failed_check_tells_every_caller_the_worker_is_unavailable(held_check):
    callers = await _two_callers()
    held_check.error = ConnectionError("down")
    held_check.gate.set()
    assert await asyncio.wait_for(asyncio.gather(*callers), 5) == [(None, False)] * 2
    assert held_check.checks == 1
