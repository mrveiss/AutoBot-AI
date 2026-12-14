# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The claim-and-write Lua script against a real Redis with RedisJSON (#18417).

The fake-Redis tests mirror the script in Python, so they cannot prove the script
itself. This runs it on a throwaway server: the one named by AUTOBOT_REDIS_STACK_TEST_ENDPOINT
(``host:port``, a Redis Stack service container in CI, #22996), else a local ``redis-stack-server``
binary it starts itself. Skipped where neither exists. The endpoint's database 15 must be empty; the
test empties it again afterwards.
"""

import asyncio
import os
import shutil
import socket
import subprocess
import time

import pytest

from autobot_memory_graph import AutoBotMemoryGraph
from autobot_memory_graph.owner_scope import OwnerScope

ENDPOINT_ENV = "AUTOBOT_REDIS_STACK_TEST_ENDPOINT"
ENDPOINT = os.environ.get(ENDPOINT_ENV, "").strip()
BINARY = shutil.which("redis-stack-server")
ENDPOINT_DB = 15  # never database 0, so a stray endpoint cannot be a real keyspace
pytestmark = pytest.mark.skipif(
    not ENDPOINT and BINARY is None,
    reason=f"{ENDPOINT_ENV} unset and redis-stack-server not installed",
)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _client(address):
    import redis.asyncio as aioredis

    host, port = address
    return aioredis.Redis(host=host, port=port, db=ENDPOINT_DB if ENDPOINT else 0, decode_responses=True)


@pytest.fixture
def server(tmp_path):
    """Yield ``(host, port)`` of a Redis Stack server: the configured endpoint, else a started binary."""
    if not ENDPOINT:
        yield from _local_server(tmp_path)
        return
    import redis

    host, _, port = ENDPOINT.rpartition(":")
    with redis.Redis(host=host, port=int(port), db=ENDPOINT_DB) as probe:
        assert probe.dbsize() == 0, f"{ENDPOINT_ENV} database {ENDPOINT_DB} is not empty"
        try:
            yield host, int(port)
        finally:
            probe.flushdb()


def _local_server(tmp_path):
    port = _free_port()
    proc = subprocess.Popen(  # noqa: S603 - fixed argv, throwaway local server
        [BINARY, "--port", str(port), "--save", "", "--dir", str(tmp_path), "--bind", "127.0.0.1"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.1).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.skip("redis-stack-server did not start")
        yield "127.0.0.1", port
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.mark.asyncio
async def test_concurrent_upserts_against_real_redis_create_one_entity(server):
    client = _client(server)
    graph = AutoBotMemoryGraph()
    graph._initialized = True
    graph.redis_client = client
    graph.knowledge_base = None

    results = await asyncio.gather(
        *[graph.get_or_create_entity("TASK", "Redis", ["a"], owner=OwnerScope.for_user("user-a")) for _ in range(8)]
    )

    keys = [k async for k in client.scan_iter(match="memory:entity:*")]
    assert len(keys) == 1
    assert sorted(created for _, created in results).count(True) == 1
    assert len({entity["id"] for entity, _ in results}) == 1
    await client.aclose()


@pytest.mark.asyncio
async def test_release_is_compare_and_delete_against_real_redis(server):
    from autobot_memory_graph import entity_upsert

    client = _client(server)
    graph = AutoBotMemoryGraph()
    graph._initialized = True
    graph.redis_client = client
    key = entity_upsert.name_index_key("Redis")

    await client.set(key, "new")  # a re-claim after the releaser read "old"
    await entity_upsert.release_name(graph, "Redis", "old")
    assert await client.get(key) == "new"

    await entity_upsert.release_name(graph, "Redis", "new")
    assert await client.get(key) is None
    await client.aclose()
