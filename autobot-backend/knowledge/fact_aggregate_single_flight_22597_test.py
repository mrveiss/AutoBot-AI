# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What callers of one shared fact scan see when one leaves or the scan fails (#22597)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import knowledge.fact_aggregate as agg

_ROW = {"metadata": {"category": "c"}, "size": 1}


@pytest.fixture
def held_scan(monkeypatch):
    """``_scan_rows`` held open: the scan count, the gate, and the error it raises when the gate opens."""
    state = SimpleNamespace(scans=0, gate=asyncio.Event(), error=None)

    async def _scan(_kb):
        state.scans += 1
        await state.gate.wait()
        if state.error:
            raise state.error
        return [_ROW]

    monkeypatch.setattr(agg, "_scan_rows", _scan)
    return state


async def _two_callers(kb):
    callers = [asyncio.ensure_future(agg.fact_rows(kb)) for _ in range(2)]
    for _ in range(3):
        await asyncio.sleep(0)
    return callers


@pytest.mark.asyncio
async def test_a_cancelled_caller_leaves_the_scan_to_the_others(held_scan):
    first, second = await _two_callers(SimpleNamespace())
    first.cancel()
    held_scan.gate.set()
    assert await asyncio.wait_for(second, 5) == (_ROW,)
    assert first.cancelled() and held_scan.scans == 1


@pytest.mark.asyncio
async def test_a_failed_scan_reaches_every_caller_and_the_next_one_scans_again(held_scan):
    kb = SimpleNamespace()
    callers = await _two_callers(kb)
    held_scan.error = ConnectionError("down")
    held_scan.gate.set()
    outcomes = await asyncio.wait_for(asyncio.gather(*callers, return_exceptions=True), 5)
    assert outcomes == [held_scan.error, held_scan.error] and held_scan.scans == 1
    held_scan.error = None
    assert await asyncio.wait_for(agg.fact_rows(kb), 5) == (_ROW,)
    assert held_scan.scans == 2
