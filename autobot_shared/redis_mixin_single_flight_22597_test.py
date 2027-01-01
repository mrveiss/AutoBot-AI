# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Concurrent first uses of ``AsyncRedisClientLockedMixin`` share one client setup (#22597)."""

import asyncio

import pytest

from autobot_shared import redis_mixin


@pytest.mark.asyncio
async def test_a_cancelled_first_caller_leaves_the_setup_to_the_others(monkeypatch):
    release = asyncio.Event()
    calls = []

    async def _client(database):
        calls.append(database)
        await release.wait()
        return object()

    monkeypatch.setattr(redis_mixin, "get_async_redis_client", _client)
    owner = redis_mixin.AsyncRedisClientLockedMixin()
    first = asyncio.create_task(owner._get_redis())
    second = asyncio.create_task(owner._get_redis())
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    first.cancel()
    await asyncio.wait((first,))
    release.set()
    client = await second
    assert client is not None and owner._redis is client
    assert calls == ["main"]
