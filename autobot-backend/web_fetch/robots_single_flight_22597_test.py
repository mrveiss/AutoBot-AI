# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Concurrent ``RobotsCache`` misses of one domain share one load (#22597)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import web_fetch.robots as robots

_URL = "https://a.test/page"


@pytest.fixture
def held_fetch(monkeypatch):
    """The robots fetch held open: the domains asked, the gate, and the error it raises when the gate opens."""
    state = SimpleNamespace(domains=[], gate=asyncio.Event(), error=None)

    async def _fetch(domain: str) -> str:
        state.domains.append(domain)
        await state.gate.wait()
        if state.error:
            raise state.error
        return ""

    monkeypatch.setattr(robots, "_fetch_robots_text", _fetch)
    return state


async def _callers(cache: robots.RobotsCache, *urls: str) -> list[asyncio.Task]:
    tasks = [asyncio.ensure_future(cache.is_allowed(url)) for url in urls]
    for _ in range(3):
        await asyncio.sleep(0)
    return tasks


@pytest.mark.asyncio
async def test_one_domain_is_loaded_once_and_another_is_not_held_behind_it(held_fetch):
    callers = await _callers(robots.RobotsCache(), _URL, _URL, "https://b.test/")
    assert held_fetch.domains == ["https://a.test", "https://b.test"]
    held_fetch.gate.set()
    assert await asyncio.wait_for(asyncio.gather(*callers), 5) == [True, True, True]


@pytest.mark.asyncio
async def test_a_cancelled_caller_leaves_the_load_to_the_others(held_fetch):
    first, second = await _callers(robots.RobotsCache(), _URL, _URL)
    first.cancel()
    held_fetch.gate.set()
    assert await asyncio.wait_for(second, 5) is True
    assert first.cancelled() and len(held_fetch.domains) == 1


@pytest.mark.asyncio
async def test_a_failure_reaches_every_caller_and_is_not_cached(held_fetch):
    cache = robots.RobotsCache()
    callers = await _callers(cache, _URL, _URL)
    held_fetch.error = OSError("down")
    held_fetch.gate.set()
    outcomes = await asyncio.wait_for(asyncio.gather(*callers, return_exceptions=True), 5)
    assert outcomes == [held_fetch.error, held_fetch.error] and len(held_fetch.domains) == 1
    held_fetch.error = None
    assert await asyncio.wait_for(cache.is_allowed(_URL), 5) is True
    assert len(held_fetch.domains) == 2
