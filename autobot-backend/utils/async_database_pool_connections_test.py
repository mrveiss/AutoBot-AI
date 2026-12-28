# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""AsyncSQLiteConnectionPool hands out connections instead of waiting on its own lock (#18456)."""

import asyncio

import pytest

from utils.async_database_pool import AsyncSQLiteConnectionPool

#: Only ends a hang; no assertion depends on how long a call takes.
_HANG_GUARD = 30


async def _select(pool: AsyncSQLiteConnectionPool, value: int) -> int:
    async with pool.get_connection() as conn:
        cursor = await conn.execute("SELECT ?", (value,))
        return (await cursor.fetchone())[0]


@pytest.mark.asyncio
async def test_the_first_connection_is_handed_out(tmp_path):
    pool = AsyncSQLiteConnectionPool(str(tmp_path / "a.db"), pool_size=1)
    try:
        assert await asyncio.wait_for(_select(pool, 7), _HANG_GUARD) == 7
        assert pool.get_stats()["total_connections_created"] == 1
    finally:
        await pool.close_all()


@pytest.mark.asyncio
async def test_an_empty_pool_below_its_limit_grows(tmp_path):
    """The second caller of ``_create_connection`` holds the lock too."""
    pool = AsyncSQLiteConnectionPool(str(tmp_path / "b.db"), pool_size=6, timeout=0.01)

    async def grow():
        await pool._initialize_pool()
        held = [await pool._acquire_connection() for _ in range(6)]
        for conn in held:
            await pool._return_connection(conn)

    try:
        await asyncio.wait_for(grow(), _HANG_GUARD)
        assert pool.get_stats()["total_connections_created"] == 6
    finally:
        await pool.close_all()


@pytest.mark.asyncio
async def test_a_failed_use_frees_its_place(tmp_path):
    """A closed connection that still counted would leave a pool of one empty for good."""
    pool = AsyncSQLiteConnectionPool(str(tmp_path / "c.db"), pool_size=1, timeout=0.01)

    async def fail_then_use():
        with pytest.raises(ValueError):
            async with pool.get_connection():
                raise ValueError("planted")
        return await _select(pool, 3)

    try:
        assert await asyncio.wait_for(fail_then_use(), _HANG_GUARD) == 3
        assert pool.get_stats()["total_connections_created"] == 1
    finally:
        await pool.close_all()


@pytest.mark.asyncio
async def test_a_caller_that_got_nothing_is_not_counted_as_done(tmp_path):
    pool = AsyncSQLiteConnectionPool(str(tmp_path / "d.db"), pool_size=1, timeout=0.01)

    async def second_caller_finds_it_taken():
        async with pool.get_connection():
            with pytest.raises(asyncio.TimeoutError):
                await _select(pool, 1)
            assert pool.get_stats()["active_connections"] == 1

    try:
        await asyncio.wait_for(second_caller_finds_it_taken(), _HANG_GUARD)
        assert pool.get_stats()["active_connections"] == 0
    finally:
        await pool.close_all()
