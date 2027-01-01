# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Fenced claims (#23236): each primitive, and what it answers at each crash point."""

import fakeredis
import pytest
import pytest_asyncio

from autobot_shared.coordination import claim_fencing as fencing
from autobot_shared.coordination.work_claims import HolderError

FAMILY = fencing.FencedClaims("analytics", "t:run:", "t:last:", "t:inflight:", "t:mark:")
SCOPE = "source:atlas"
CLAIM, LAST = "t:run:source:atlas", "t:last:source:atlas"
TTL_S, LAST_TTL_S, MARK_TTL_MS = 30, 3000, 60_000
SHORT_MARK_TTL_MS = 1000
WRITE = "return redis.call('set', K[1], A[1])"


@pytest_asyncio.fixture
async def redis():
    client = fakeredis.FakeAsyncRedis(server=fakeredis.FakeServer(), decode_responses=True)
    yield client
    await client.aclose()


async def _acquire(redis, holder):
    return await fencing.acquire_fenced(redis, FAMILY, SCOPE, holder, ttl_s=TTL_S, last_ttl_s=LAST_TTL_S)


async def _renew(redis, holder):
    return await fencing.renew_or_revive(redis, FAMILY, SCOPE, holder, ttl_s=TTL_S, last_ttl_s=LAST_TTL_S)


async def _write(redis, holder):
    return await redis.eval(*fencing.guarded_call(FAMILY, SCOPE, holder, WRITE, ["t:data"], [holder]))


@pytest.mark.asyncio
async def test_acquire_writes_the_claim_and_its_last_owner_and_a_loser_writes_nothing(redis):
    assert await _acquire(redis, "a") == 1
    assert (await redis.get(CLAIM), await redis.get(LAST)) == ("a", "a")
    assert 0 < await redis.ttl(CLAIM) <= TTL_S < await redis.ttl(LAST) <= LAST_TTL_S
    assert await _acquire(redis, "b") == 0
    assert (await redis.get(CLAIM), await redis.get(LAST)) == ("a", "a")


@pytest.mark.asyncio
@pytest.mark.parametrize("holder", ["", "   ", None])
async def test_a_blank_holder_claims_nothing(redis, holder):
    with pytest.raises(HolderError):
        await _acquire(redis, holder)
    assert not await redis.exists(CLAIM)


@pytest.mark.asyncio
async def test_a_dead_holders_lapsed_claim_is_free_and_the_new_holder_supersedes_it(redis):
    await _acquire(redis, "a")
    await redis.delete(CLAIM)  # the TTL ran out
    assert await _acquire(redis, "b") == 1
    assert await _renew(redis, "a") == 0 and await _write(redis, "a") is None
    assert await redis.get(CLAIM) == "b"


@pytest.mark.asyncio
async def test_a_lapsed_claim_nobody_took_is_revived_by_its_last_owner_only(redis):
    await _acquire(redis, "a")
    await redis.delete(CLAIM)
    assert await _renew(redis, "b") == 0
    assert await fencing.owns(redis, FAMILY, SCOPE, "a") is True
    assert await _renew(redis, "a") == 2
    assert await _renew(redis, "a") == 1
    assert await redis.get(CLAIM) == "a"


@pytest.mark.asyncio
async def test_a_holder_who_came_and_went_still_supersedes_the_earlier_one(redis):
    await _acquire(redis, "a")
    await redis.delete(CLAIM)
    await _acquire(redis, "b")
    assert await fencing.release_fenced(redis, FAMILY, SCOPE, "b") is True
    assert await _renew(redis, "a") == 0
    assert await fencing.owns(redis, FAMILY, SCOPE, "a") is False
    assert await _write(redis, "a") is None and not await redis.exists("t:data")


@pytest.mark.asyncio
async def test_after_redis_lost_its_keys_the_former_holder_owns_nothing(redis):
    await _acquire(redis, "a")
    await redis.flushall()
    assert await fencing.owns(redis, FAMILY, SCOPE, "a") is False
    assert await _renew(redis, "a") == 0 and await _write(redis, "a") is None
    assert await _acquire(redis, "b") == 1


@pytest.mark.asyncio
async def test_release_frees_only_the_holders_own_claim(redis):
    await _acquire(redis, "a")
    assert await fencing.release_fenced(redis, FAMILY, SCOPE, "b") is False
    assert await redis.get(CLAIM) == "a"


@pytest.mark.asyncio
async def test_a_guarded_write_lands_for_the_owner_and_unguarded_for_no_claim(redis):
    await _acquire(redis, "a")
    assert await _write(redis, "a") and await redis.get("t:data") == "a"
    assert await _write(redis, "b") is None and await redis.get("t:data") == "a"
    assert await redis.eval(*fencing.unguarded_call(WRITE, ["t:data"], ["free"]))
    assert await redis.get("t:data") == "free"


@pytest.mark.asyncio
async def test_a_marked_write_holds_the_scope_until_it_is_dropped(redis):
    await _acquire(redis, "a")
    assert await fencing.mark_inflight(redis, FAMILY, SCOPE, "a", "a:1", MARK_TTL_MS) == 1
    await redis.delete(CLAIM)
    assert await _acquire(redis, "b") == -1 and not await redis.exists(CLAIM)
    before = await redis.zscore("t:inflight:source:atlas", "a:1")
    await fencing.renew_inflight(redis, FAMILY, SCOPE, "a:1", 10 * MARK_TTL_MS)
    assert await redis.zscore("t:inflight:source:atlas", "a:1") > before
    assert await _acquire(redis, "b") == -1
    await fencing.drop_inflight(redis, FAMILY, SCOPE, "a:1")
    assert await _acquire(redis, "b") == 1
    assert await fencing.mark_inflight(redis, FAMILY, SCOPE, "a", "a:2", MARK_TTL_MS) is None


@pytest.mark.asyncio
async def test_a_shorter_mark_does_not_shorten_the_life_of_a_longer_one(redis):
    await _acquire(redis, "a")
    await fencing.mark_inflight(redis, FAMILY, SCOPE, "a", "a:long", MARK_TTL_MS)
    await fencing.mark_inflight(redis, FAMILY, SCOPE, "a", "a:short", SHORT_MARK_TTL_MS)
    assert await redis.pttl(FAMILY.inflight_key(SCOPE)) > SHORT_MARK_TTL_MS
    await fencing.drop_inflight(redis, FAMILY, SCOPE, "a:short")
    await redis.delete(CLAIM)
    assert await _acquire(redis, "b") == -1


@pytest.mark.asyncio
@pytest.mark.parametrize("ttl_s, last_ttl_s", [(0, LAST_TTL_S), (-1, LAST_TTL_S), (TTL_S, 0), (TTL_S, TTL_S - 1)])
async def test_a_lifetime_that_would_fail_part_way_is_refused_and_writes_nothing(redis, ttl_s, last_ttl_s):
    with pytest.raises(ValueError):
        await fencing.acquire_fenced(redis, FAMILY, SCOPE, "a", ttl_s=ttl_s, last_ttl_s=last_ttl_s)
    assert not await redis.exists(CLAIM) and not await redis.exists(LAST)
    await redis.set(LAST, "a")
    with pytest.raises(ValueError):
        await fencing.renew_or_revive(redis, FAMILY, SCOPE, "a", ttl_s=ttl_s, last_ttl_s=last_ttl_s)
    assert not await redis.exists(CLAIM) and await redis.ttl(LAST) == -1


@pytest.mark.asyncio
@pytest.mark.parametrize("holder", ["", "   ", None])
async def test_a_blank_holder_owns_nothing(redis, holder):
    assert await fencing.owns(redis, FAMILY, SCOPE, holder) is False


@pytest.mark.asyncio
async def test_a_holderless_mark_is_taken_once_and_cleared_only_by_its_token(redis):
    token = "mine"
    assert await fencing.try_mark(redis, FAMILY, SCOPE, token, ttl_s=TTL_S) is True
    assert 0 < await redis.ttl(FAMILY.mark_key(SCOPE)) <= TTL_S
    assert await fencing.try_mark(redis, FAMILY, SCOPE, "other", ttl_s=TTL_S) is False
    assert await fencing.release_mark(redis, FAMILY, SCOPE, "other") is False
    assert await fencing.release_mark(redis, FAMILY, SCOPE, token) is True


@pytest.mark.asyncio
async def test_claims_written_as_plain_strings_by_the_running_version_are_understood(redis):
    await redis.set(CLAIM, "old-task", ex=TTL_S)
    await redis.set(LAST, "old-task", ex=LAST_TTL_S)
    assert await _acquire(redis, "new-task") == 0
    assert await fencing.owns(redis, FAMILY, SCOPE, "old-task") is True
    assert await _renew(redis, "old-task") == 1
