# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Async connection pools, kept per event loop (#23826).

A connection belongs to the loop that opened it, so ``RedisConnectionManager`` hands a pool only to the loop it
was stored for: each live loop has one pool per pool key. A closed loop's pools are dropped at the next
``get`` or ``add``. The loop object itself is the key, never its ``id``, which a later loop may reuse. The
weak mapping does not by itself free a loop: a connected pool refers to its loop, so the closed-loop drop does.
A loop that is stopped but never closed keeps its pools.

Every method is safe to call from several threads.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import weakref

import redis.asyncio as async_redis

logger = logging.getLogger(__name__)


class LoopPools:
    """``(event loop, pool key) -> pool``."""

    def __init__(self) -> None:
        self._by_loop: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, async_redis.ConnectionPool]]
        self._by_loop = weakref.WeakKeyDictionary()
        self._lock = threading.Lock()

    def get(self, loop: asyncio.AbstractEventLoop, key: str) -> async_redis.ConnectionPool | None:
        """The pool stored for *loop*, or None."""
        with self._lock:
            self._drop_closed_loops()
            return self._by_loop.get(loop, {}).get(key)

    def add(self, loop: asyncio.AbstractEventLoop, key: str, pool: async_redis.ConnectionPool) -> None:
        """Store *pool* for *loop*, unless that loop already has one for *key*."""
        with self._lock:
            self._drop_closed_loops()
            self._by_loop.setdefault(loop, {}).setdefault(key, pool)

    def take_all(self) -> list[tuple[asyncio.AbstractEventLoop, async_redis.ConnectionPool]]:
        """Remove every pool and return it with its loop."""
        with self._lock:
            taken = [(loop, pool) for loop, pools in list(self._by_loop.items()) for pool in pools.values()]
            self._by_loop.clear()
        return taken

    def __len__(self) -> int:
        with self._lock:
            return sum(len(pools) for pools in list(self._by_loop.values()))

    def _drop_closed_loops(self) -> None:
        """A closed loop's connections can no longer be closed; dropping the pool leaves them to the GC."""
        for loop in [loop for loop in list(self._by_loop) if loop.is_closed()]:
            self._by_loop.pop(loop, None)


async def close_pool_on_loop(loop: asyncio.AbstractEventLoop, pool: async_redis.ConnectionPool, timeout: float) -> None:
    """Close *pool* on the loop that owns it, waiting at most *timeout* seconds for another loop.

    A loop that is not running cannot close it, so the pool is left to the GC.
    """
    if loop is asyncio.get_running_loop():
        await pool.aclose()  # type: ignore[attr-defined]
        return
    if not loop.is_running():
        return
    closing = pool.aclose()  # type: ignore[attr-defined]
    handed_over = asyncio.wrap_future(asyncio.run_coroutine_threadsafe(closing, loop))
    done, _ = await asyncio.wait((handed_over,), timeout=timeout)
    if not done:
        raise TimeoutError(f"the pool's own event loop did not close it within {timeout}s")
    if not handed_over.cancelled():
        handed_over.result()


async def close_pools(
    pools: list[tuple[asyncio.AbstractEventLoop, async_redis.ConnectionPool]], timeout: float
) -> None:
    """Close every pool on its own loop, all at once, so that one slow loop costs one *timeout*, not one each."""
    closes = (close_pool_on_loop(loop, pool, timeout) for loop, pool in pools)
    for error in await asyncio.gather(*closes, return_exceptions=True):
        if isinstance(error, BaseException):
            logger.warning("Error closing async pool: %r", error)


__all__ = ["LoopPools", "close_pool_on_loop", "close_pools"]
