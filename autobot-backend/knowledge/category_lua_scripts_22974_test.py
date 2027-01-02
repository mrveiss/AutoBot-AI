# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The category Lua scripts run as written, and the Python fake agrees with them (#22974).

``SetRedis.eval`` re-implements each script in Python and dispatches by script identity, so a change to the
Lua text alone never reached a test. Here every script the fake mirrors is executed for real (fakeredis with
lupa) over the same scenarios as the fake, and both must return the same value and leave the same state.
"""

import fakeredis.aioredis as fakeredis_async
import pytest

from autobot_shared.redis_utils import HSET_IF_EXISTS_LUA, decode_redis_value
from knowledge import category_quarantine as cq
from testkit.read_path_fakes_16665 import SetRedis

# No importorskip: CI declares fakeredis[lua] (requirements-ci-test.txt), and without lupa every
# eval below raises, so a dropped dependency fails these tests instead of silently skipping them.

FACT, FACTS, HELD, COUNT = "fact:f1", "cat:facts", "cat:held", "category:c1"
MEMBERSHIP_ARGS = (FACT, FACTS, HELD, COUNT)

#: (id, script, keys, argv, seed hashes, seed sets, expected reply)
SCENARIOS = [
    ("set-missing-hash", HSET_IF_EXISTS_LUA, [FACT], ["category_id", "c1"], {}, {}, 0),
    ("set-existing-hash", HSET_IF_EXISTS_LUA, [FACT], ["category_id", "c1"], {FACT: {"content": "x"}}, {}, 1),
    ("member-moved", cq._MEMBERSHIP_LUA, MEMBERSHIP_ARGS, ["c1", "f1", "1"], {FACT: {"category_id": "c2"}}, {}, 0),
    ("member-no-hash", cq._MEMBERSHIP_LUA, MEMBERSHIP_ARGS, ["c1", "f1", "1"], {}, {}, 0),
    ("member-join-held", cq._MEMBERSHIP_LUA, MEMBERSHIP_ARGS, ["c1", "f1", "1"], {FACT: {"category_id": "c1"}}, {}, 1),
    (
        "member-join-open",
        cq._MEMBERSHIP_LUA,
        MEMBERSHIP_ARGS,
        ["c1", "f1", "0"],
        {FACT: {"category_id": "c1"}},
        {HELD: {"f1"}},
        1,
    ),
    (
        "member-rejoin-no-double-count",
        cq._MEMBERSHIP_LUA,
        MEMBERSHIP_ARGS,
        ["c1", "f1", "1"],
        {FACT: {"category_id": "c1"}, COUNT: {"fact_count": "4"}},
        {FACTS: {"f1"}},
        1,
    ),
    (
        "leave-counts-once",
        cq._LEAVE_LUA,
        MEMBERSHIP_ARGS,
        ["c1", "f1"],
        {COUNT: {"fact_count": "3"}},
        {FACTS: {"f1", "f2"}, HELD: {"f1"}},
        1,
    ),
    ("leave-not-a-member", cq._LEAVE_LUA, MEMBERSHIP_ARGS, ["c1", "f1"], {COUNT: {"fact_count": "3"}}, {}, 1),
    (
        "leave-moved",
        cq._LEAVE_LUA,
        MEMBERSHIP_ARGS,
        ["c1", "f1"],
        {FACT: {"category_id": "c2"}, COUNT: {"fact_count": "0"}},
        {FACTS: {"f1"}},
        1,
    ),
    (
        "leave-refused-for-a-newer-fact",
        cq._LEAVE_LUA,
        MEMBERSHIP_ARGS,
        ["c1", "f1"],
        {FACT: {"category_id": "c1"}, COUNT: {"fact_count": "1"}},
        {FACTS: {"f1"}, HELD: {"f1"}},
        0,
    ),
    ("floor-missing-field", cq._FLOOR_DECR_LUA, [COUNT], ["fact_count"], {}, {}, None),
    ("floor-at-zero", cq._FLOOR_DECR_LUA, [COUNT], ["fact_count"], {COUNT: {"fact_count": "0"}}, {}, 0),
    ("floor-decrements", cq._FLOOR_DECR_LUA, [COUNT], ["fact_count"], {COUNT: {"fact_count": "3"}}, {}, 3),
]
IDS = [s[0] for s in SCENARIOS]


def _fake_state(fake: SetRedis):
    hashes = {
        k: {decode_redis_value(f): decode_redis_value(v) for f, v in row.items()}
        for k, row in fake.hashes.items()
        if row
    }
    return hashes, {k: {decode_redis_value(m) for m in v} for k, v in fake.sets.items() if v}


async def _real_state(real, hash_keys, set_keys):
    hashes = {}
    for key in hash_keys:
        row = await real.hgetall(key)
        if row:
            hashes[key] = {decode_redis_value(f): decode_redis_value(v) for f, v in row.items()}
    sets = {}
    for key in set_keys:
        members = await real.smembers(key)
        if members:
            sets[key] = {decode_redis_value(m) for m in members}
    return hashes, sets


@pytest.fixture
def real():
    import fakeredis

    return fakeredis_async.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


async def _seed(real, fake, hashes, sets):
    for key, row in hashes.items():
        await real.hset(key, mapping=row)
        fake.hashes[key] = {k.encode(): v.encode() for k, v in row.items()}
    for key, members in sets.items():
        await real.sadd(key, *members)
        fake.sets[key] = set(members)


@pytest.mark.parametrize("scenario", SCENARIOS, ids=IDS)
async def test_real_script_and_fake_agree(real, scenario):
    """The real Lua gives the expected reply and the fake leaves identical state (so each moves with the other)."""
    _, script, keys, argv, hashes, sets, expected = scenario
    fake = SetRedis()
    await _seed(real, fake, hashes, sets)

    real_reply = await real.eval(script, len(keys), *keys, *argv)
    fake_reply = await fake.eval(script, len(keys), *keys, *argv)

    assert real_reply == expected
    assert fake_reply == expected
    touched = {FACT, COUNT}, {FACTS, HELD}
    assert await _real_state(real, *touched) == _fake_state(fake)


async def test_set_category_never_recreates_a_deleted_hash(real):
    """Without the EXISTS guard, an assign after a delete would leave a stub hash holding only category_id."""
    assert await real.eval(HSET_IF_EXISTS_LUA, 1, FACT, "category_id", "c1") == 0
    assert await real.exists(FACT) == 0


@pytest.mark.parametrize("stored_again", [True, False])
async def test_a_deleted_fact_takes_no_entry_from_one_stored_again_in_the_category(real, stored_again):
    """#24249: the delete took the earlier hash; the one that is there by now may name the same category."""
    members = cq.FACTS_KEY.format("c1")
    await real.sadd(members, "f1", "f2")
    await real.hset(COUNT, "fact_count", 2)
    if stored_again:
        await real.hset(FACT, "category_id", "c1")

    await cq.unindex_deleted_fact(real, "f1", "c1")

    assert await real.smembers(members) == ({"f1", "f2"} if stored_again else {"f2"})
    assert await real.hget(COUNT, "fact_count") == ("2" if stored_again else "1")


async def test_take_hash_returns_the_category_it_deleted(real):
    """``_TAKE_HASH_AS_READ_LUA`` is not mirrored by the fake; its real behaviour is pinned here."""
    await real.hset(FACT, mapping={"category_id": "c1", "content": "x"})
    assert await real.eval(cq._TAKE_HASH_AS_READ_LUA, 1, FACT, "other", "") == [-1, None]
    assert await real.eval(cq._TAKE_HASH_AS_READ_LUA, 1, FACT, "x", "") == [1, "c1"]
    assert await real.exists(FACT) == 0
    assert await real.eval(cq._TAKE_HASH_AS_READ_LUA, 1, FACT, "x", "") == [0, None]
