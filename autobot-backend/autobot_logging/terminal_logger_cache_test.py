# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The cached terminal command list is read only when it holds what the log file holds (#24448)."""

from __future__ import annotations

import fakeredis.aioredis
import pytest

from autobot_logging.terminal_logger import TerminalLogger

SESSION = "s1"
CACHE_KEY = f"chat:session:{SESSION}:terminal"


@pytest.fixture
def redis():
    return fakeredis.aioredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


@pytest.fixture
def terminal(tmp_path, redis):
    return TerminalLogger(redis_client=redis, data_dir=str(tmp_path))


async def _run(terminal, command: str) -> None:
    await terminal.log_command(SESSION, command, "manual")


async def _commands(terminal, **kwargs) -> list:
    return [entry["command"] for entry in await terminal.get_recent_commands(SESSION, **kwargs)]


@pytest.mark.asyncio
async def test_a_failed_push_removes_the_copy_so_the_newest_command_is_read(terminal, redis, monkeypatch):
    await _run(terminal, "first")
    assert await _commands(terminal) == ["first"]  # read from the file, which warms the copy

    async def refuse(*_args):
        raise ConnectionError("redis down")

    with monkeypatch.context() as patch:
        patch.setattr(redis, "lpushx", refuse)
        patch.setattr(redis, "lpush", refuse)
        await _run(terminal, "second")

    assert not await redis.exists(CACHE_KEY)
    assert await _commands(terminal) == ["second", "first"]


@pytest.mark.asyncio
async def test_a_push_after_the_copy_expired_does_not_make_a_partial_copy(terminal, redis):
    await _run(terminal, "first")
    await _commands(terminal)
    await redis.delete(CACHE_KEY)  # the copy expired

    await _run(terminal, "second")

    assert await _commands(terminal) == ["second", "first"]


@pytest.mark.asyncio
async def test_a_short_read_warms_the_whole_copy_newest_first(terminal, redis):
    for command in ("first", "second", "third"):
        await _run(terminal, command)

    assert await _commands(terminal, limit=1) == ["third"]
    await _run(terminal, "fourth")

    assert await _commands(terminal) == ["fourth", "third", "second", "first"]


@pytest.mark.asyncio
async def test_the_refill_is_one_transaction(terminal, redis, monkeypatch):
    """A push between two of the refill's commands would be lost, and a reader would see half a list."""
    await redis.rpush(CACHE_KEY, '{"command": "older"}')
    pipeline_class = type(redis.pipeline())
    run = pipeline_class._execute_transaction
    transactions = []

    async def record(pipe, connection, commands, *rest):
        transactions.append([args[0] for args, _options in commands])
        return await run(pipe, connection, commands, *rest)

    monkeypatch.setattr(pipeline_class, "_execute_transaction", record)

    await terminal._warm_cache(SESSION, [{"command": "second"}, {"command": "first"}])

    assert transactions == [["DEL", "RPUSH", "EXPIRE"]]
    assert await _commands(terminal) == ["second", "first"]
    assert 0 < await redis.ttl(CACHE_KEY) <= terminal.cache_ttl
