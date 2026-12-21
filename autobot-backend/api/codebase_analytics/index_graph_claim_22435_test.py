# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
# flake8: noqa: F811 -- the imported pytest fixture is re-declared as a test parameter
"""One code-graph build per source (#22435): the graph claim, FIFO admission, liveness, the queue script."""

import asyncio
import json
import os
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from api import knowledge_code_indexing as kci
from api.codebase_analytics import index_dedup, progress_tracker
from api.codebase_analytics.endpoints import indexing
from api.codebase_analytics.index_one_job_per_source_22435_test import (  # noqa: F401 (fixture)
    _claim_gone,
    started,
    wait_until,
)
from constants.path_constants import PATH


@pytest.fixture
def graph_builds(started, monkeypatch):
    """The graph claim on the shared fake Redis, with a build that runs until released."""
    gate, runs = asyncio.Event(), []

    async def fake_run(task_id, source_id, root_dir, force, *, trigger):
        runs.append(task_id)
        await gate.wait()
        return True

    monkeypatch.setattr(kci, "run_code_index", fake_run)
    monkeypatch.setattr(kci, "create_index_task", AsyncMock())
    yield type("G", (), {"gate": gate, "runs": runs, "redis": started.redis})
    gate.set()


async def _end_builds(graph_builds):
    """Let the builds the test started finish: the leak guard judges the body, before the fixture's teardown."""
    graph_builds.gate.set()
    builds = [t for t in asyncio.all_tasks() if t.get_name().startswith("index_code:")]
    await asyncio.gather(*builds, return_exceptions=True)


def test_the_graph_claim_key_is_not_the_analytics_source_key():
    assert index_dedup.graph_key("atlas") != index_dedup.source_key("atlas", None)


@pytest.mark.asyncio
async def test_two_concurrent_triggers_produce_one_build(graph_builds):
    first, second = await asyncio.gather(
        kci.queue_code_index("atlas", "/clone/atlas", trigger="route"),
        kci.queue_code_index("atlas", "/clone/atlas", trigger="route"),
    )
    await wait_until(lambda: len(graph_builds.runs) >= 1)
    await asyncio.sleep(0)  # a second build, were one wrongly started, would have run by now
    assert first == second == graph_builds.runs[0] and len(graph_builds.runs) == 1
    await _end_builds(graph_builds)


@pytest.mark.asyncio
async def test_a_trigger_after_the_build_ended_starts_a_new_one(graph_builds):
    first = await kci.queue_code_index("atlas", "/clone/atlas", trigger="route")
    graph_builds.gate.set()
    await wait_until(lambda: _claim_gone(graph_builds.redis, "graph:atlas"))
    second = await kci.queue_code_index("atlas", "/clone/atlas", trigger="route")
    assert second != first


@pytest.mark.asyncio
async def test_a_graph_build_does_not_block_the_analytics_scan_of_the_source(graph_builds, started):
    await kci.queue_code_index("atlas", "/clone/atlas", trigger="route")
    answer = await indexing.start_or_queue_index("atlas", "/clone/atlas")
    assert answer["status"] == "started"
    await _end_builds(graph_builds)


@pytest.mark.asyncio
async def test_a_failed_start_gives_the_graph_claim_back(graph_builds, monkeypatch):
    monkeypatch.setattr(kci, "create_index_task", AsyncMock(side_effect=RuntimeError("down")))
    with pytest.raises(RuntimeError):
        await kci.queue_code_index("atlas", "/clone/atlas", trigger="route")
    assert await _claim_gone(graph_builds.redis, "graph:atlas")


@pytest.mark.asyncio
async def test_a_request_while_the_queue_is_not_yet_drained_joins_behind_it(started, monkeypatch):
    promote = MagicMock()
    monkeypatch.setattr(indexing, "fire_and_forget", promote)
    indexing._index_queue.append({"source_id": "borealis", "root_path": "/clone/borealis"})
    answer = await indexing.start_or_queue_index("atlas", "/clone/atlas")  # nothing runs: a job just finished
    assert (answer["status"], answer["position"]) == ("queued", 2)
    assert not started.launched
    promote.assert_called_once()
    promote.call_args.args[0].close()


@pytest.mark.asyncio
async def test_a_claim_map_entry_alone_does_not_make_a_holder_live(started):
    index_dedup._running["source:atlas"] = "t-dead"
    started.states["t-dead"] = {"status": "failed"}
    assert await index_dedup._is_live("t-dead") is False


async def _real_redis():
    """A client on the real Redis the python-suite job provides, over the transport the resolver names.

    Outside CI an unreachable Redis skips; in CI it fails naming where it looked, so green proves the script.
    """
    from redis.asyncio import Redis

    from autobot_shared.redis_management.endpoint import resolve_redis_endpoint

    endpoint = resolve_redis_endpoint()
    client = Redis.from_url(endpoint.url())  # the URL keeps the TLS setting the resolver chose
    try:
        await client.ping()
    except Exception as exc:
        await client.aclose()
        where = f"{endpoint.host}:{endpoint.port}"
        assert not os.environ.get("CI"), f"CI has no Redis at {where} to run the script against: {exc}"
        pytest.skip(f"no Redis at {where} to run the script against: {exc}")
    return client


@pytest.mark.asyncio
async def test_the_real_script_removes_what_python_keys_name():
    client = await _real_redis()
    list_key = f"test:index_queue_script:{uuid.uuid4().hex}"
    entries = [
        {"source_id": None, "root_path": None},
        {"source_id": 5, "root_path": "/p"},
        {"source_id": "", "root_path": "/q"},
        {"root_path": "/q"},
        {"source_id": "atlas", "root_path": "/clone/atlas"},
    ]
    try:
        await client.rpush(list_key, "not json", *[json.dumps(e) for e in entries])
        for entry in entries[:4]:
            await client.eval(
                progress_tracker._REMOVE_BY_KEY_LUA,
                1,
                list_key,
                index_dedup.entry_key(entry),
                "all",
                str(PATH.PROJECT_ROOT),
            )
        left = [item.decode("utf-8") for item in await client.lrange(list_key, 0, -1)]
        assert left == ["not json", json.dumps(entries[4])]
    finally:
        await client.delete(list_key)
        await client.aclose()


@pytest.mark.asyncio
async def test_keep_first_removes_only_the_duplicates_in_a_real_redis():
    client = await _real_redis()
    list_key = f"test:index_queue_keep_first:{uuid.uuid4().hex}"
    first = json.dumps({"source_id": "atlas", "root_path": "/a", "queued_at": "1"})
    dup = json.dumps({"source_id": "atlas", "root_path": "/a", "queued_at": "2"})
    other = json.dumps({"source_id": "borealis", "root_path": "/b"})
    try:
        await client.rpush(list_key, first, other, dup)
        removed = await client.eval(
            progress_tracker._REMOVE_BY_KEY_LUA, 1, list_key, "source:atlas", "dups", str(PATH.PROJECT_ROOT)
        )
        left = [item.decode("utf-8") for item in await client.lrange(list_key, 0, -1)]
        assert (removed, left) == (1, [first, other])
    finally:
        await client.delete(list_key)
        await client.aclose()


@pytest.mark.asyncio
async def test_keep_first_keeps_the_first_of_byte_identical_entries_in_place():
    """Queue [S, T, S] with identical S: the first S stays at the head (T14); a head LREM would leave [T, S]."""
    client = await _real_redis()
    list_key = f"test:index_queue_identical:{uuid.uuid4().hex}"
    atlas = json.dumps({"source_id": "atlas", "root_path": "/a"})
    borealis = json.dumps({"source_id": "borealis", "root_path": "/b"})
    try:
        await client.rpush(list_key, atlas, borealis, atlas, atlas)
        keys = (list_key, "source:atlas", "dups", str(PATH.PROJECT_ROOT))
        await client.eval(progress_tracker._REMOVE_BY_KEY_LUA, 1, *keys)
        left = [item.decode("utf-8") for item in await client.lrange(list_key, 0, -1)]
        assert left == [atlas, borealis]
    finally:
        await client.delete(list_key)
        await client.aclose()
