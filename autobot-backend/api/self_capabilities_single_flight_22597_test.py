# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Concurrent endpoint discoveries of one route table share one crawl (#22597)."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

import api.self_capabilities as sc

_APP = SimpleNamespace(routes=[])


@pytest.fixture
def held_crawl(monkeypatch):
    """The schema crawl (run in a thread) held open: its count, the gate, and the error it then raises."""
    state = SimpleNamespace(crawls=0, gate=threading.Event(), error=None)

    def _paths(_app):
        state.crawls += 1
        state.gate.wait(5)
        if state.error:
            raise state.error
        return {"/x": {"get": {}}}

    monkeypatch.setattr(sc, "_openapi_paths", _paths)
    monkeypatch.setattr(sc, "_cache", None)
    return state


async def _two_callers() -> list[asyncio.Task]:
    tasks = [asyncio.ensure_future(sc.discover_endpoints(_APP)) for _ in range(2)]
    for _ in range(3):
        await asyncio.sleep(0)
    return tasks


@pytest.mark.asyncio
async def test_concurrent_callers_share_one_crawl(held_crawl):
    callers = await _two_callers()
    held_crawl.gate.set()
    first, second = await asyncio.wait_for(asyncio.gather(*callers), 5)
    assert first is second and held_crawl.crawls == 1


@pytest.mark.asyncio
async def test_a_cancelled_caller_leaves_the_crawl_to_the_others(held_crawl):
    first, second = await _two_callers()
    first.cancel()
    held_crawl.gate.set()
    assert (await asyncio.wait_for(second, 5))["total_endpoints"] == 1
    assert first.cancelled() and held_crawl.crawls == 1


@pytest.mark.asyncio
async def test_a_failure_reaches_every_caller_and_the_next_one_crawls_again(held_crawl):
    callers = await _two_callers()
    held_crawl.error = RuntimeError("bad schema")
    held_crawl.gate.set()
    outcomes = await asyncio.wait_for(asyncio.gather(*callers, return_exceptions=True), 5)
    assert outcomes == [held_crawl.error, held_crawl.error] and held_crawl.crawls == 1
    held_crawl.error = None
    assert (await asyncio.wait_for(sc.discover_endpoints(_APP), 5))["total_endpoints"] == 1
    assert held_crawl.crawls == 2
