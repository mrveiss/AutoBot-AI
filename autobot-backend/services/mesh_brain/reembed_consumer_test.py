# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Tests for the mesh:reembed_queue consumer (#20535)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import fakeredis.aioredis
import pytest

from autobot_shared.env_registry import REGISTRY
from initialization import lifespan, mesh_reembed_startup
from services.knowledge.sync_queue import SyncReason
from services.mesh_brain import reembed_consumer as rc
from services.mesh_brain.staleness_propagator import _REEMBED_QUEUE_KEY, enqueue_for_reembedding


@pytest.fixture
def redis():
    return fakeredis.aioredis.FakeRedis(decode_responses=True)


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    """What the tests count on, whatever the environment they run in sets (#21781)."""
    monkeypatch.setattr(rc, "MAX_ATTEMPTS", 3)
    monkeypatch.setattr(rc, "BATCH", 100)
    monkeypatch.setattr(rc, "ENABLED", True)


@pytest.fixture
def docs(tmp_path):
    (tmp_path / "a.md").write_text("a", encoding="utf-8")
    return tmp_path


def _consumer(redis, docs, reindex):
    return rc.ReembedConsumer(redis, reindex=reindex, root=docs)


@pytest.mark.asyncio
async def test_pushed_item_is_reembedded(redis, docs):
    reindex = AsyncMock()
    await enqueue_for_reembedding(redis, ["a.md"])
    assert await _consumer(redis, docs, reindex).drain() == 1
    reindex.assert_awaited_once_with(str((docs / "a.md").resolve()))
    assert await redis.llen(rc.QUEUE_KEY) == 0
    assert await redis.llen(rc.PROCESSING_KEY) == 0


@pytest.mark.asyncio
async def test_failing_item_is_retried_then_dead_lettered(redis, docs):
    reindex = AsyncMock(side_effect=RuntimeError("down"))
    consumer = _consumer(redis, docs, reindex)
    await redis.rpush(rc.QUEUE_KEY, "a.md")
    for _ in range(rc.MAX_ATTEMPTS):
        await consumer.drain()
    assert reindex.await_count == rc.MAX_ATTEMPTS
    assert await _consumer(redis, docs, reindex).dead_letters() == ["a.md"]
    assert await redis.llen(rc.QUEUE_KEY) == 0
    assert await redis.llen(rc.PROCESSING_KEY) == 0


@pytest.mark.asyncio
async def test_unresolvable_item_is_dead_lettered_without_reindex(redis, docs):
    reindex = AsyncMock()
    await redis.rpush(rc.QUEUE_KEY, "missing.md", "../escape.md")
    await _consumer(redis, docs, reindex).drain()
    reindex.assert_not_awaited()
    assert await redis.lrange(rc.DEAD_KEY, 0, -1) == ["missing.md", "../escape.md"]


@pytest.mark.asyncio
async def test_orphans_from_a_dead_leader_return_to_the_queue(redis, docs):
    await redis.rpush(rc.PROCESSING_KEY, "a.md")
    successor = _consumer(redis, docs, AsyncMock())
    assert await successor.recover_orphans() == 0, "it does not hold the lease yet"
    assert await successor.lease.update_leadership() is True
    assert await successor.recover_orphans() == 1
    assert await redis.lrange(rc.QUEUE_KEY, 0, -1) == ["a.md"]


@pytest.mark.asyncio
async def test_only_one_consumer_holds_the_lease(redis, docs):
    first, second = (_consumer(redis, docs, AsyncMock()) for _ in range(2))
    with patch("autobot_shared.leader_lease.get_async_redis_client", AsyncMock(return_value=redis)):
        assert await first.lease.update_leadership() is True
        assert await second.lease.update_leadership() is False


@pytest.mark.asyncio
async def test_startup_registers_the_consumer():
    """Control: fails if the lifespan init stops starting the consumer."""
    app = SimpleNamespace(state=SimpleNamespace())
    start = AsyncMock(return_value=("consumer", "task"))
    with patch.object(rc, "start_reembed_consumer", start):
        await mesh_reembed_startup.start_mesh_reembed_consumer(app)
    start.assert_awaited_once()
    assert app.state.mesh_reembed_consumer == "consumer"


@pytest.mark.asyncio
@pytest.mark.parametrize("scheduler_enabled", [False, True])
async def test_lifespan_starts_the_consumer_whatever_the_scheduler_flag(scheduler_enabled):
    """#20535: the consumer deletes nothing, so it runs with the MeshBrainScheduler flag on or off."""
    app = SimpleNamespace(state=SimpleNamespace())
    scheduler = SimpleNamespace(start=AsyncMock())
    cfg = SimpleNamespace(misc=SimpleNamespace(mesh_brain_scheduler_enabled=scheduler_enabled))
    start = AsyncMock(return_value=("consumer", "task"))
    stub = SimpleNamespace(MeshBrainScheduler=lambda: scheduler)
    with (
        patch.object(rc, "start_reembed_consumer", start),
        patch("autobot_shared.ssot_config.config", cfg),
        patch.dict("sys.modules", {"services.mesh_brain.scheduler": stub}),
    ):
        await lifespan._init_mesh_brain_scheduler(app)
    start.assert_awaited_once()
    assert app.state.mesh_reembed_consumer == "consumer"
    assert scheduler.start.await_count == int(scheduler_enabled)


@pytest.mark.asyncio
async def test_failed_id_is_not_retried_in_the_same_drain(redis, docs):
    """A short outage must not burn every attempt inside one pass."""
    reindex = AsyncMock(side_effect=RuntimeError("down"))
    consumer = _consumer(redis, docs, reindex)
    await redis.rpush(rc.QUEUE_KEY, "a.md")
    assert await consumer.drain() == 1
    assert reindex.await_count == 1
    assert [rc._entry(raw) for raw in await redis.lrange(rc.QUEUE_KEY, 0, -1)] == [("a.md", 1)]


class _VirtualClockLease:
    """The slice of Redis a ``LeaderLease`` uses (``set NX PX``, compare-and-extend ``eval``) on a clock the
    test advances by hand, so no real time passes and the expiry is exact (#21102)."""

    def __init__(self):
        self.now_ms = 0
        self._owner = None
        self._expires_ms = 0

    def _holder(self):
        return self._owner if self.now_ms < self._expires_ms else None

    async def set(self, key, worker_id, nx, px):
        if self._holder() is not None:
            return None
        self._owner, self._expires_ms = worker_id, self.now_ms + px
        return True

    async def eval(self, script, numkeys, key, worker_id, ttl_ms):
        if self._holder() != worker_id:
            return 0
        self._expires_ms = self.now_ms + int(ttl_ms)
        return 1


async def _long_drain(redis, docs, *, refresh_per_item):
    """Drain 6 items of 100 ms each under a 400 ms lease; return what a rival polling every 25 ms won."""
    items, step_ms, poll_ms = 6, 100, 25
    clock = _VirtualClockLease()
    stolen = []

    async def lease_client(database="main"):
        return clock

    async def slow(path):
        for _ in range(step_ms // poll_ms):
            clock.now_ms += poll_ms
            stolen.append(await rival.lease.try_acquire_or_refresh())

    first = _consumer(redis, docs, slow)
    rival = _consumer(redis, docs, AsyncMock())
    for consumer in (first, rival):
        consumer.lease.ttl_ms = step_ms * 4  # shorter than the whole drain (items * step_ms)
        consumer.lease._client_factory = lease_client
    await redis.set(rc.LEASE_KEY, first.lease.worker_id)  # only the clock decides here, not the check of each step
    if not refresh_per_item:
        first.lease.hold_or_refresh = AsyncMock(return_value=True)  # the drain never extends the lease
    await redis.rpush(rc.QUEUE_KEY, *["a.md"] * items)
    assert await first.lease.update_leadership() is True
    assert await first.drain() == items
    return stolen


@pytest.mark.asyncio
async def test_lease_stays_held_across_a_long_drain(redis, docs):
    """The drain outlasts the lease TTL; refreshing as it goes keeps a rival worker out."""
    stolen = await _long_drain(redis, docs, refresh_per_item=True)
    assert len(stolen) >= 1, "the rival never polled, so nothing was tested"
    assert not any(stolen)


@pytest.mark.asyncio
async def test_rival_takes_the_lease_when_the_drain_does_not_refresh_it(redis, docs):
    """Control: without the per-item refresh the same drain loses the lease, so the test above can fail."""
    stolen = await _long_drain(redis, docs, refresh_per_item=False)
    assert any(stolen)


def test_lease_ttl_outlives_the_interval():
    assert rc.LEASE_TTL_MS > rc.INTERVAL_S * 1000


@pytest.mark.asyncio
async def test_stop_waits_for_the_task_before_releasing_the_lease():
    order = []

    async def loop():
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            await asyncio.sleep(0)  # still unwinding after the cancel
            order.append("task finished")
            raise

    task = asyncio.create_task(loop())
    await asyncio.sleep(0)
    lease = SimpleNamespace(release=AsyncMock(side_effect=lambda: order.append("released")))
    app = SimpleNamespace(
        state=SimpleNamespace(mesh_reembed_consumer=SimpleNamespace(lease=lease), mesh_reembed_task=task)
    )
    await mesh_reembed_startup.stop_mesh_reembed_consumer(app)
    assert order == ["task finished", "released"]


def test_consumer_reads_the_key_the_producer_writes():
    assert rc.QUEUE_KEY == _REEMBED_QUEUE_KEY


@pytest.mark.asyncio
async def test_what_a_failed_step_left_is_retried_on_the_next_tick(redis, docs):
    """#21781: the leader itself takes it up again, without a change of leadership."""
    consumer = _consumer(redis, docs, AsyncMock(side_effect=[RuntimeError("down"), None]))
    await redis.rpush(rc.QUEUE_KEY, "a.md")
    settle = consumer._settle
    consumer._settle = AsyncMock(side_effect=ConnectionError("redis lost"))
    assert await consumer.lease.update_leadership() is True
    with pytest.raises(ConnectionError):
        await consumer._tick()
    assert await redis.lrange(rc.PROCESSING_KEY, 0, -1) == ["a.md"]

    consumer._settle = settle
    await consumer._tick()
    assert await redis.llen(rc.PROCESSING_KEY) == await redis.llen(rc.QUEUE_KEY) == 0
    assert await redis.llen(rc.DEAD_KEY) == 0


class _StopsAfter:
    """Lets a client send *count* commands, a script being one, and then stops its worker."""

    def __init__(self, redis, count):
        self.left = count
        self._send = redis.execute_command
        redis.execute_command = self.send

    async def send(self, *args, **options):
        if self.left == 0:
            raise asyncio.CancelledError
        self.left -= 1
        return await self._send(*args, **options)


@pytest.mark.asyncio
@pytest.mark.parametrize("fate", ["dead letter", "retry", "done"])
async def test_a_stop_at_any_point_leaves_one_entry(docs, fate):
    """#21781: whichever command is the last one, the next leader ends with the item in one place, once."""
    stops = 0
    for count in range(20):
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        item = "missing.md" if fate == "dead letter" else "a.md"
        await redis.rpush(rc.QUEUE_KEY, item)
        outcome = AsyncMock(side_effect=RuntimeError("down") if fate == "retry" else None)
        stopped, successor = _consumer(redis, docs, outcome), _consumer(redis, docs, outcome)
        assert await stopped.lease.update_leadership() is True
        worker = _StopsAfter(redis, count)
        try:
            await stopped._tick()
        except asyncio.CancelledError:
            stops += 1
        worker.left = -1  # the successor is not stopped
        await redis.delete(rc.LEASE_KEY)
        assert await successor.lease.update_leadership() is True
        await successor.recover_orphans()
        places = [await redis.lrange(key, 0, -1) for key in (rc.QUEUE_KEY, rc.PROCESSING_KEY, rc.DEAD_KEY)]
        left = [rc._entry(raw)[0] for raw in sum(places, [])]
        handled = fate == "done" and outcome.await_count == 1
        assert left == [item] or (handled and left == []), (count, places)
        if fate == "dead letter":
            await successor._tick()
            assert await redis.lrange(rc.DEAD_KEY, 0, -1) == [item], count
    assert 0 < stops < 20, "every command must have been the last one once, and the whole pass must have run too"


@pytest.mark.asyncio
@pytest.mark.parametrize("fate", ["dead letter", "retry", "done"])
async def test_a_worker_paused_past_its_lease_changes_nothing(redis, docs, fate, monkeypatch):
    """#21781: its successor took the item over while it was in hand, and is working on it."""
    monkeypatch.setattr(rc, "MAX_ATTEMPTS", 1 if fate == "dead letter" else 3)
    successor = _consumer(redis, docs, AsyncMock())

    async def paused(path):
        await redis.set(rc.LEASE_KEY, "successor")
        successor.lease.worker_id = "successor"
        assert await successor.recover_orphans() == 1
        assert [await successor._move(rc.QUEUE_KEY, rc.PROCESSING_KEY) for _ in range(2)] == ["b.md", "a.md"]
        await redis.rpush(rc.QUEUE_KEY, "c.md")
        if fate != "done":
            raise RuntimeError("down")

    await redis.rpush(rc.QUEUE_KEY, "a.md", "b.md")
    assert await _consumer(redis, docs, paused).drain() == 1, "it takes no other item either"
    assert await redis.lrange(rc.PROCESSING_KEY, 0, -1) == ["b.md", "a.md"], "both claims are the successor's"
    assert await redis.lrange(rc.QUEUE_KEY, 0, -1) == ["c.md"]
    assert await redis.llen(rc.DEAD_KEY) == 0


@pytest.mark.asyncio
async def test_two_entries_of_one_document_have_a_budget_each(redis, docs):
    """#21781: counted by document, two entries reached the limit of three after two passes."""
    reindex = AsyncMock(side_effect=RuntimeError("down"))
    consumer = _consumer(redis, docs, reindex)
    await redis.rpush(rc.QUEUE_KEY, "a.md", "a.md")
    for passes in range(1, rc.MAX_ATTEMPTS):
        await consumer.drain()
        assert [rc._entry(raw) for raw in await redis.lrange(rc.QUEUE_KEY, 0, -1)] == [("a.md", passes)] * 2
    await consumer.drain()
    assert reindex.await_count == 2 * rc.MAX_ATTEMPTS
    assert await redis.lrange(rc.DEAD_KEY, 0, -1) == ["a.md", "a.md"]


@pytest.mark.parametrize("name", ["a.md", "{draft}.md", "{}", '{"doc_id": "a.md"}', "{1: 2}"])
def test_any_id_the_producer_writes_is_read_as_it_is(name):
    assert rc._entry(name) == (name, 0)
    assert rc._entry(rc._retry(name, 2)) == (name, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("item", ["", '{"doc_id": "", "attempts": 1}', '{"doc_id": "a.md", "attempts": 1e999}'])
async def test_an_item_without_an_id_or_a_count_that_can_be_read_gets_a_dead_letter(redis, docs, item):
    """#21781: the empty id left no trace, and the count that is no whole number came back for ever."""
    reindex = AsyncMock()
    await redis.rpush(rc.QUEUE_KEY, item)
    assert await _consumer(redis, docs, reindex).drain() == 1
    reindex.assert_not_awaited()
    assert await redis.lrange(rc.DEAD_KEY, 0, -1) == [rc._entry(item)[0]]
    assert await redis.llen(rc.PROCESSING_KEY) + await redis.llen(rc.QUEUE_KEY) == 0


@pytest.mark.asyncio
async def test_an_id_no_file_can_have_does_not_hold_up_the_others(redis, docs):
    """#21781: a NUL in it raised outside the item and ended the pass."""
    reindex = AsyncMock()
    await redis.rpush(rc.QUEUE_KEY, "bad\0name.md", "a.md")
    assert await _consumer(redis, docs, reindex).drain() == 2
    reindex.assert_awaited_once()
    assert await redis.lrange(rc.DEAD_KEY, 0, -1) == ["bad\0name.md"]


@pytest.mark.asyncio
async def test_handing_over_needs_the_queue_only(monkeypatch):
    """#21781: a vector store or model that is down used up the attempts, though the queue took the document."""
    queue = SimpleNamespace(enqueue_sync=AsyncMock())
    monkeypatch.setattr("services.knowledge.sync_queue.get_document_sync_queue", lambda: queue)
    down = AsyncMock(return_value=False)
    monkeypatch.setattr("services.knowledge.doc_indexer.DocIndexerService.initialize", down)
    await rc.enqueue_reindex("/docs/a.md")
    queue.enqueue_sync.assert_awaited_once_with("/docs/a.md", SyncReason.CONTENT_CHANGED)
    down.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_start_without_redis_drains_when_redis_is_back(redis, docs, monkeypatch):
    """#21781: the missing client was kept, and the consumer never drained."""
    answers = AsyncMock(side_effect=[None, redis])
    monkeypatch.setattr(rc, "get_async_redis_client", answers)
    reindex = AsyncMock()
    consumer = rc.ReembedConsumer(reindex=reindex, root=docs)
    await redis.rpush(rc.QUEUE_KEY, "a.md")
    assert await consumer.lease.update_leadership() is False
    assert await consumer.lease.update_leadership() is True
    await consumer._tick()
    reindex.assert_awaited_once()
    assert answers.await_count == 2, "the client is kept once there is one"


@pytest.mark.parametrize("value", ["0", "-5"])
def test_a_batch_or_interval_of_nothing_still_drains(monkeypatch, value):
    """#21781: 0 took no item, and gave the lease a lifetime that Redis refuses."""
    for name in ("BATCH", "INTERVAL_S", "LEASE_TTL_MS"):
        monkeypatch.setenv(f"AUTOBOT_MESH_REEMBED_{name}", value)
    assert (rc.batch_from_env(), rc.interval_s_from_env(), rc.lease_ttl_ms_from_env()) == (1, 1, 2000)
    monkeypatch.delenv("AUTOBOT_MESH_REEMBED_LEASE_TTL_MS")
    assert rc.lease_ttl_ms_from_env() == 4000


def test_a_lease_is_never_shorter_than_two_intervals(monkeypatch):
    """#21781: a lease of 5 s with a refresh every 30 s would be free most of the time."""
    monkeypatch.setenv("AUTOBOT_MESH_REEMBED_INTERVAL_S", "30")
    monkeypatch.setenv("AUTOBOT_MESH_REEMBED_LEASE_TTL_MS", "5000")
    assert rc.lease_ttl_ms_from_env() == 60000
    monkeypatch.setenv("AUTOBOT_MESH_REEMBED_LEASE_TTL_MS", "90000")
    assert rc.lease_ttl_ms_from_env() == 90000


@pytest.mark.parametrize("name", ["BATCH", "INTERVAL_S", "LEASE_TTL_MS", "MAX_ATTEMPTS"])
def test_every_default_is_within_its_own_bounds(name):
    spec = REGISTRY[f"AUTOBOT_MESH_REEMBED_{name}"]
    low, high = spec.range
    assert low <= spec.default <= high


@pytest.mark.asyncio
async def test_a_cancelled_shutdown_is_not_swallowed():
    """#21781: the cancellation of the shutdown itself is not taken for the end of the task."""
    unwinding = asyncio.Event()
    finish = asyncio.Event()

    async def loop():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            unwinding.set()
            await finish.wait()

    task = asyncio.create_task(loop())
    await asyncio.sleep(0)
    lease = SimpleNamespace(release=AsyncMock())
    app = SimpleNamespace(
        state=SimpleNamespace(mesh_reembed_consumer=SimpleNamespace(lease=lease), mesh_reembed_task=task)
    )
    shutdown = asyncio.create_task(mesh_reembed_startup.stop_mesh_reembed_consumer(app))
    await unwinding.wait()
    shutdown.cancel()
    with pytest.raises(asyncio.CancelledError):
        await shutdown
    lease.release.assert_not_awaited()
    finish.set()
    await task


@pytest.mark.asyncio
async def test_an_error_that_ended_the_loop_is_reported_and_the_lease_is_freed():
    async def broken():
        raise RuntimeError("loop died")

    task = asyncio.create_task(broken())
    await asyncio.wait({task})
    lease = SimpleNamespace(release=AsyncMock())
    app = SimpleNamespace(
        state=SimpleNamespace(mesh_reembed_consumer=SimpleNamespace(lease=lease), mesh_reembed_task=task)
    )
    with pytest.raises(RuntimeError, match="loop died"):
        await mesh_reembed_startup.stop_mesh_reembed_consumer(app)
    lease.release.assert_awaited_once()
