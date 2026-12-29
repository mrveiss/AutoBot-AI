# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the shared Redis leader lease (GH#12835).

Leader election was implemented twice with a byte-identical Lua script. These
tests cover the single extracted implementation, in particular the atomic
compare-and-extend that exists so a GC pause cannot produce two leaders.
"""

import asyncio
from unittest.mock import AsyncMock, patch

import fakeredis
import pytest

from autobot_shared.leader_lease import LeaderLease, LeaderLeaseLost
from autobot_shared.redis_utils import COMPARE_AND_PEXPIRE_LUA


def _lease(**kw) -> LeaderLease:
    return LeaderLease(key="test:leader", database="knowledge", worker_id="worker-1", label="Test", **kw)


def _redis(**kw) -> AsyncMock:
    r = AsyncMock()
    for name, value in kw.items():
        getattr(r, name).return_value = value
    return r


@pytest.mark.asyncio
async def test_acquires_with_set_nx_when_not_leader():
    redis = _redis(set=True)
    with patch("autobot_shared.leader_lease.get_async_redis_client", return_value=redis):
        lease = _lease()
        assert await lease.try_acquire_or_refresh() is True

    kwargs = redis.set.call_args.kwargs
    assert kwargs["nx"] is True, "must not steal a lease another worker holds"
    assert kwargs["px"] == lease.ttl_ms
    redis.eval.assert_not_called()


@pytest.mark.asyncio
async def test_contended_acquisition_returns_false():
    """SET NX returns None when another worker already holds the key."""
    redis = _redis(set=None)
    with patch("autobot_shared.leader_lease.get_async_redis_client", return_value=redis):
        assert await _lease().try_acquire_or_refresh() is False


@pytest.mark.asyncio
async def test_refresh_uses_atomic_lua_when_already_leader():
    """The held path must compare-and-extend in ONE round-trip (the #12835 guarantee)."""
    redis = _redis(set=True, eval=1)
    with patch("autobot_shared.leader_lease.get_async_redis_client", return_value=redis):
        lease = _lease()
        await lease.update_leadership()
        assert lease.is_leader is True

        redis.set.reset_mock()
        assert await lease.try_acquire_or_refresh() is True

    redis.eval.assert_awaited_once()
    redis.set.assert_not_called()  # no non-atomic GET->PEXPIRE fallback
    script, numkeys, key, worker, ttl = redis.eval.call_args.args
    assert script == COMPARE_AND_PEXPIRE_LUA
    assert numkeys == 1 and key == "test:leader" and worker == "worker-1"
    assert ttl == lease.ttl_ms and isinstance(ttl, int)  # the shared helper sends milliseconds as an int


@pytest.mark.asyncio
async def test_lease_stolen_by_another_worker_is_not_extended():
    """Lua returns 0 when the key no longer holds our id — we must drop leadership."""
    redis = _redis(set=True, eval=0)
    with patch("autobot_shared.leader_lease.get_async_redis_client", return_value=redis):
        lease = _lease()
        await lease.update_leadership()
        assert lease.is_leader is True

        lost = []
        assert await lease.update_leadership(on_lost=lambda: lost.append(1)) is False
        assert lease.is_leader is False
        assert lost == [1], "on_lost must fire so the worker stops its work"


@pytest.mark.asyncio
async def test_transition_hooks_fire_once_per_change():
    redis = _redis(set=True, eval=1)
    with patch("autobot_shared.leader_lease.get_async_redis_client", return_value=redis):
        lease = _lease()
        acquired = []
        await lease.update_leadership(on_acquired=lambda: acquired.append(1))
        await lease.update_leadership(on_acquired=lambda: acquired.append(1))

    assert acquired == [1], "on_acquired must not re-fire while leadership is retained"


@pytest.mark.asyncio
async def test_async_hooks_are_awaited():
    redis = _redis(set=True)
    calls = []

    async def hook():
        calls.append("awaited")

    with patch("autobot_shared.leader_lease.get_async_redis_client", return_value=redis):
        await _lease().update_leadership(on_acquired=hook)

    assert calls == ["awaited"]


@pytest.mark.asyncio
async def test_unavailable_redis_does_not_grant_leadership():
    """No Redis must mean no leader — never a default-yes."""
    with patch("autobot_shared.leader_lease.get_async_redis_client", return_value=None):
        assert await _lease().try_acquire_or_refresh() is False


@pytest.mark.asyncio
async def test_redis_error_does_not_grant_leadership():
    redis = AsyncMock()
    redis.set.side_effect = RuntimeError("connection reset")
    with patch("autobot_shared.leader_lease.get_async_redis_client", return_value=redis):
        assert await _lease().try_acquire_or_refresh() is False


async def _release_with_holder(holder: str) -> tuple[LeaderLease, str | None]:
    """Lead, let *holder* own the key, release; return the lease and the key after."""
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    with patch("autobot_shared.leader_lease.get_async_redis_client", return_value=redis):
        lease = _lease()
        await lease.update_leadership()
        await redis.set("test:leader", holder)
        await lease.release()
    return lease, await redis.get("test:leader")


@pytest.mark.asyncio
async def test_release_only_deletes_a_lease_we_still_hold():
    _, after = await _release_with_holder("worker-1")
    assert after is None


@pytest.mark.asyncio
async def test_release_does_not_delete_a_lease_another_worker_took():
    """Our lease expired and worker-2 took it — deleting would evict a live leader."""
    lease, after = await _release_with_holder("worker-2")
    assert after == "worker-2"
    assert lease.is_leader is False


@pytest.mark.asyncio
async def test_refresh_interval_is_shorter_than_the_lease():
    """A refresh slower than the TTL would drop a lease that is still held."""
    lease = _lease()
    assert lease.refresh_s * 1000 < lease.ttl_ms


def test_worker_id_defaults_are_unique_per_process():
    a = LeaderLease(key="k")
    assert a.worker_id and "-" in a.worker_id


async def _held(redis, **kw) -> LeaderLease:
    async def _client(**_kw):
        return redis

    lease = _lease(client_factory=_client, refresh_s=0.02, **kw)
    assert await lease.hold_or_refresh() is True
    return lease


@pytest.mark.asyncio
async def test_work_longer_than_the_lease_keeps_it_and_lets_go_of_it_at_the_end():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    lease = await _held(redis, ttl_ms=1000)

    async def _work():
        await asyncio.sleep(1.2)
        return await redis.get("test:leader")

    assert await lease.run_while_held(_work) == "worker-1"
    assert await redis.get("test:leader") is None


@pytest.mark.asyncio
async def test_work_is_cancelled_when_another_worker_has_the_lease():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    lease, ended = await _held(redis), []

    async def _work():
        try:
            await redis.set("test:leader", "worker-2")
            await asyncio.Event().wait()
        finally:
            ended.append(True)

    with pytest.raises(LeaderLeaseLost):
        await asyncio.wait_for(lease.run_while_held(_work), timeout=5)
    assert ended == [True]
    assert await redis.get("test:leader") == "worker-2"


@pytest.mark.asyncio
async def test_one_renewal_without_an_answer_does_not_end_the_work():
    redis, asked = AsyncMock(), []
    redis.set.return_value = True
    lease = await _held(redis, ttl_ms=5000)

    async def _eval(*_args):
        asked.append(True)
        if len(asked) == 1:
            raise ConnectionError("gone")
        return 1

    async def _work():
        while len(asked) < 3:
            await asyncio.sleep(0.01)
        return "done"

    redis.eval.side_effect = _eval
    assert await asyncio.wait_for(lease.run_while_held(_work), timeout=5) == "done"


@pytest.mark.asyncio
async def test_work_is_cancelled_when_redis_stays_silent_for_the_life_of_the_lease():
    redis = AsyncMock()
    redis.set.return_value = True
    lease = await _held(redis, ttl_ms=200)
    redis.eval.side_effect = ConnectionError("gone")
    with pytest.raises(LeaderLeaseLost):
        await asyncio.wait_for(lease.run_while_held(asyncio.Event().wait), timeout=5)


async def _never_answers(*_args):
    await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_work_is_cancelled_when_redis_accepts_the_renewal_and_never_answers():
    """#24142: the renewal was waited for without a limit, and the work went on after the lease had ended."""
    redis = AsyncMock()
    redis.set.return_value = True
    lease = await _held(redis, ttl_ms=200)
    redis.eval.side_effect = _never_answers
    with pytest.raises(LeaderLeaseLost):
        await asyncio.wait_for(lease.run_while_held(asyncio.Event().wait), timeout=5)


@pytest.mark.asyncio
async def test_the_result_is_not_held_back_by_a_release_without_an_answer():
    redis = AsyncMock()
    redis.set.return_value = True
    lease = await _held(redis, ttl_ms=200)
    redis.eval.side_effect = _never_answers
    assert await asyncio.wait_for(lease.run_while_held(AsyncMock(return_value="done")), timeout=5) == "done"


@pytest.mark.asyncio
async def test_the_error_of_the_work_reaches_the_caller_and_the_lease_is_free():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    lease = await _held(redis)

    async def _work():
        raise ValueError("no")

    with pytest.raises(ValueError):
        await lease.run_while_held(_work)
    assert await redis.get("test:leader") is None
