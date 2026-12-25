# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An async Redis pool is used only on the event loop it was built on (#23826)."""

import asyncio
import threading
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.redis_management.connection_manager import RedisConnectionManager
from autobot_shared.redis_management.loop_pools import close_pool_on_loop

_WAIT_S = 5


def _private_manager() -> RedisConnectionManager:
    """A full manager that is not the singleton, so its pools reach no other test."""
    mgr = object.__new__(RedisConnectionManager)
    mgr.__init__()
    return mgr


async def _cancel_the_rest() -> None:
    rest = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
    for task in rest:
        task.cancel()
    await asyncio.gather(*rest, return_exceptions=True)


@contextmanager
def _loop_on_a_thread():
    """A live event loop running on its own thread."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        yield loop
    finally:
        _submit(loop, _cancel_the_rest()).result(_WAIT_S)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(_WAIT_S)
        loop.close()


def _submit(loop, coro):
    return asyncio.run_coroutine_threadsafe(coro, loop)


def test_two_live_loops_each_keep_one_pool_of_their_own():
    mgr = _private_manager()
    with _loop_on_a_thread() as first, _loop_on_a_thread() as second:
        started = {first: threading.Event(), second: threading.Event()}
        release = {first: asyncio.Event(), second: asyncio.Event()}
        built = []

        async def _build(name, decode_responses=None):
            loop = asyncio.get_running_loop()
            built.append(loop)
            started[loop].set()
            await release[loop].wait()
            return MagicMock()

        with patch.object(mgr, "_create_async_pool", _build):
            builds = {}
            for loop in (first, second):  # both builds are in flight at once
                builds[loop] = _submit(loop, mgr._ensure_async_pool_exists("main"))
                assert started[loop].wait(_WAIT_S)
            for loop in (first, second):
                loop.call_soon_threadsafe(release[loop].set)
            pools = {loop: build.result(_WAIT_S) for loop, build in builds.items()}
            assert pools[first] is not pools[second]
            for loop in (first, second, first, second):
                assert _submit(loop, mgr._ensure_async_pool_exists("main")).result(_WAIT_S) is pools[loop]

        assert built == [first, second]
        assert len(mgr._async_pools) == 2


def test_a_pool_left_by_a_closed_loop_is_not_handed_out_without_a_reset():
    mgr = _private_manager()
    old_pool, new_pool = MagicMock(), MagicMock()

    async def _connected(name, decode_responses=None):
        old_pool.loop = asyncio.get_running_loop()  # a connected pool keeps its loop alive
        return old_pool

    with patch.object(mgr, "_create_async_pool", _connected):
        assert asyncio.run(mgr._ensure_async_pool_exists("main")) is old_pool

    async def _ensure_and_count():  # counted while the loop is alive: the store does not keep a finished one
        return await mgr._ensure_async_pool_exists("main"), len(mgr._async_pools)

    with patch.object(mgr, "_create_async_pool", AsyncMock(return_value=new_pool)):
        assert asyncio.run(_ensure_and_count()) == (new_pool, 1)


def test_close_all_closes_each_pool_on_the_loop_that_owns_it():
    mgr = _private_manager()
    closed_on = {}

    def _pool(name):
        async def _close():
            closed_on[name] = asyncio.get_running_loop()

        return MagicMock(aclose=_close)

    async def _store_own_and_close():
        mgr._async_pools.add(asyncio.get_running_loop(), "main", _pool("own"))
        await asyncio.wait_for(mgr.close_all(), _WAIT_S)
        return asyncio.get_running_loop()

    stopped = asyncio.new_event_loop()
    try:
        with _loop_on_a_thread() as other:
            mgr._async_pools.add(other, "main", _pool("other"))
            mgr._async_pools.add(stopped, "main", _pool("stopped"))
            own = asyncio.run(_store_own_and_close())
    finally:
        stopped.close()

    assert closed_on == {"own": own, "other": other}
    assert len(mgr._async_pools) == 0


def test_a_loop_that_does_not_close_its_pool_is_not_waited_for_without_limit():
    async def _never_closes():
        await asyncio.get_running_loop().create_future()

    async def _close_from_here(other):
        closing = close_pool_on_loop(other, MagicMock(aclose=_never_closes), 0.05)
        await asyncio.wait_for(closing, _WAIT_S)

    with _loop_on_a_thread() as other:
        with pytest.raises(TimeoutError, match="did not close it within"):
            asyncio.run(_close_from_here(other))


def test_close_all_closes_the_pools_of_other_loops_at_the_same_time():
    mgr = _private_manager()
    closing = {"first": threading.Event(), "second": threading.Event()}
    closed = []

    def _pool(name, peer):
        async def _close():
            closing[name].set()
            assert await asyncio.to_thread(closing[peer].wait, _WAIT_S / 2)  # one at a time never gets here
            closed.append(name)

        return MagicMock(aclose=_close)

    with _loop_on_a_thread() as first, _loop_on_a_thread() as second:
        mgr._async_pools.add(first, "main", _pool("first", "second"))
        mgr._async_pools.add(second, "main", _pool("second", "first"))
        asyncio.run(asyncio.wait_for(mgr.close_all(), _WAIT_S * 2))

    assert sorted(closed) == ["first", "second"]


def test_a_pool_that_fails_to_close_does_not_stop_the_others():
    mgr = _private_manager()
    broken = MagicMock(aclose=AsyncMock(side_effect=ConnectionError("gone")))
    sound = MagicMock(aclose=AsyncMock())

    async def _close():
        mgr._async_pools.add(asyncio.get_running_loop(), "main", broken)
        mgr._async_pools.add(asyncio.get_running_loop(), "cache", sound)
        await mgr.close_all()

    asyncio.run(_close())

    broken.aclose.assert_awaited_once()
    sound.aclose.assert_awaited_once()


def test_close_all_has_closed_the_sync_pools_before_it_waits_for_an_async_one():
    mgr = _private_manager()
    sync_pool = MagicMock()
    mgr._sync_pools["main"] = sync_pool

    async def _never_closes():
        await asyncio.get_running_loop().create_future()

    async def _cancelled_close():
        mgr._async_pools.add(asyncio.get_running_loop(), "main", MagicMock(aclose=_never_closes))
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(mgr.close_all(), 0.05)

    asyncio.run(_cancelled_close())

    sync_pool.disconnect.assert_called_once()
