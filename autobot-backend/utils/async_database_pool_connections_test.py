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
async def test_the_pool_grows_to_its_limit_and_keeps_its_connections(tmp_path):
    pool = AsyncSQLiteConnectionPool(str(tmp_path / "b.db"), pool_size=6)
    all_in = asyncio.Barrier(6)

    async def hold():
        async with pool.get_connection():
            await all_in.wait()

    try:
        await asyncio.wait_for(asyncio.gather(*(hold() for _ in range(6))), _HANG_GUARD)
        stats = pool.get_stats()
        assert (stats["total_connections_created"], stats["current_pool_size"]) == (6, 6)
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


@pytest.mark.asyncio
async def test_a_waiting_caller_gets_the_place_of_a_failed_one(tmp_path):
    pool = AsyncSQLiteConnectionPool(str(tmp_path / "e.db"), pool_size=1, timeout=_HANG_GUARD)

    async def fail_while_another_waits():
        with pytest.raises(ValueError):
            async with pool.get_connection():
                waiting = asyncio.create_task(_select(pool, 5))
                while not pool.get_stats()["max_connections_reached"]:
                    await asyncio.sleep(0)
                raise ValueError("planted")
        return await waiting

    try:
        assert await asyncio.wait_for(fail_while_another_waits(), _HANG_GUARD) == 5
    finally:
        await pool.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["pragmas", "rollback", "close"])
async def test_a_cancelled_caller_frees_its_place(tmp_path, monkeypatch, step):
    """Cancelled while opening, resetting or closing: the next caller is still served."""
    pool = AsyncSQLiteConnectionPool(str(tmp_path / "f.db"), pool_size=1, timeout=1)
    reached = asyncio.Event()
    really_close = []

    async def stand_still(*_args):
        reached.set()
        await asyncio.Event().wait()

    async def use():
        async with pool.get_connection() as conn:
            if step == "close":
                really_close.append(conn.close)
            if step != "pragmas":
                patch.setattr(conn, step, stand_still)
            if step == "close":
                raise ValueError("planted")  # the pool closes a connection after an error

    async def cancel_then_use():
        task = asyncio.create_task(use())
        await reached.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    try:
        with monkeypatch.context() as patch:
            if step == "pragmas":
                patch.setattr("utils.async_database_pool.apply_sqlite_pragmas_async", stand_still)
            await asyncio.wait_for(cancel_then_use(), _HANG_GUARD)
        assert await asyncio.wait_for(_select(pool, 9), _HANG_GUARD) == 9
        assert pool.get_stats()["total_connections_created"] == 1
    finally:
        await pool.close_all()
        for close in really_close:  # the stand-in never closed it, and its thread would keep the process alive
            await close()


@pytest.mark.asyncio
async def test_a_cancelled_close_leaves_the_rest_for_the_next_one(tmp_path, monkeypatch):
    pool = AsyncSQLiteConnectionPool(str(tmp_path / "h.db"), pool_size=3)
    all_in, reached = asyncio.Barrier(3), asyncio.Event()
    connections = []

    async def hold():
        async with pool.get_connection() as conn:
            connections.append(conn)
            await all_in.wait()

    async def stand_still():
        reached.set()
        await asyncio.Event().wait()

    async def cancel_the_first_close():
        closing = asyncio.create_task(pool.close_all())
        await reached.wait()
        closing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await closing

    await asyncio.wait_for(asyncio.gather(*(hold() for _ in range(3))), _HANG_GUARD)
    try:
        with monkeypatch.context() as patch:
            for conn in connections:
                patch.setattr(conn, "close", stand_still)
            await asyncio.wait_for(cancel_the_first_close(), _HANG_GUARD)
        assert pool.get_stats()["current_pool_size"] == 2
        await pool.close_all()
        stats = pool.get_stats()
        assert (stats["total_connections_created"], stats["current_pool_size"]) == (0, 0)
    finally:
        for conn in connections:  # closing a closed one does nothing
            await conn.close()


@pytest.mark.asyncio
async def test_a_connection_in_use_while_the_pool_closes_is_closed_afterwards(tmp_path):
    pool = AsyncSQLiteConnectionPool(str(tmp_path / "g.db"), pool_size=1)
    async with pool.get_connection():
        await pool.close_all()
    stats = pool.get_stats()
    assert (stats["total_connections_created"], stats["current_pool_size"]) == (0, 0)
    assert await asyncio.wait_for(_select(pool, 2), _HANG_GUARD) == 2
    await pool.close_all()
