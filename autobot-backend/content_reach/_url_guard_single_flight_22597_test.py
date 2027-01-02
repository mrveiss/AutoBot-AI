# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Concurrent robots.txt misses of one domain share one fetch (#22597)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import content_reach._url_guard as guard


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

    monkeypatch.setattr(guard, "_fetch_robots_text", _fetch)
    monkeypatch.setattr(guard, "_robots_cache", {})
    return state


async def _callers(*domains: str) -> list[asyncio.Task]:
    tasks = [asyncio.ensure_future(guard._get_robots_parser(domain)) for domain in domains]
    for _ in range(3):
        await asyncio.sleep(0)
    return tasks


@pytest.mark.asyncio
async def test_one_domain_is_fetched_once_and_another_is_not_held_behind_it(held_fetch):
    callers = await _callers("http://a.test", "http://a.test", "http://b.test")
    assert held_fetch.domains == ["http://a.test", "http://b.test"]
    held_fetch.gate.set()
    first, second, other = await asyncio.wait_for(asyncio.gather(*callers), 5)
    assert first is second and other is not first


@pytest.mark.asyncio
async def test_a_cancelled_caller_leaves_the_fetch_to_the_others(held_fetch):
    first, second = await _callers("http://a.test", "http://a.test")
    first.cancel()
    held_fetch.gate.set()
    assert (await asyncio.wait_for(second, 5)).can_fetch("x", "http://a.test/page")
    assert first.cancelled() and len(held_fetch.domains) == 1


@pytest.mark.asyncio
async def test_a_failure_reaches_every_caller_and_is_not_cached(held_fetch):
    callers = await _callers("http://a.test", "http://a.test")
    held_fetch.error = OSError("down")
    held_fetch.gate.set()
    outcomes = await asyncio.wait_for(asyncio.gather(*callers, return_exceptions=True), 5)
    assert outcomes == [held_fetch.error, held_fetch.error] and len(held_fetch.domains) == 1
    held_fetch.error = None
    await asyncio.wait_for(guard._get_robots_parser("http://a.test"), 5)
    assert len(held_fetch.domains) == 2
