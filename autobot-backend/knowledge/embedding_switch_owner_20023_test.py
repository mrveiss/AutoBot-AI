# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A state record that vanished is never recreated ownerless by the switch's own writes (#20023)."""

from __future__ import annotations

import pytest

from knowledge import embedding_switch as sw
from knowledge import embedding_switch_test as shared

pytestmark = pytest.mark.asyncio

MODEL, _overrides, _run = shared.MODEL, shared._overrides, shared._run
env = shared.env  # the one fixture, reused so the fake Redis and claims are not copied


async def test_a_heartbeat_on_a_vanished_record_writes_nothing_and_fails_the_run(env):
    """#20023: the heartbeat used to HSET a vanished hash back as an ownerless record that read idle."""
    env.claims.hold("owner-1")
    run = sw._Run("owner-1", MODEL, "c", sw.time.monotonic())
    with pytest.raises(RuntimeError, match="lost its state record"):
        await sw._heartbeat(run, total=5, done=2, failed=1)
    assert sw.STATE_KEY not in env.redis.hashes, "an ownerless record was recreated"
    assert (await sw.switch_status())["state"] == sw.ORPHANED, "the claim is still held (#21017)"
    env.claims.held.clear()
    assert await sw.switch_status() == {"failed_ids": [], "state": "idle"}
    assert await sw.request_switch_cancel(actor="admin") == "none"
    await sw.note_write("f1")
    assert not env.redis.sets.get(sw.PENDING_KEY), "a write was noted against a record nobody owns"


async def test_a_heartbeat_with_a_foreign_owner_writes_nothing(env):
    env.claims.hold("owner-1")
    await sw._set_state(state="building", owner="owner-2", model=MODEL, collection="c")
    before = dict(env.redis.hashes[sw.STATE_KEY])
    with pytest.raises(RuntimeError, match="lost its state record"):
        await sw._heartbeat(sw._Run("owner-1", MODEL, "c", sw.time.monotonic()), done=9)
    assert env.redis.hashes[sw.STATE_KEY] == before, "a newer run's record was written by the old one"


async def test_a_heartbeat_with_the_matching_owner_records_progress(env):
    env.claims.hold("owner-1")
    await sw._set_state(state="building", owner="owner-1")
    await sw._heartbeat(sw._Run("owner-1", MODEL, "c", sw.time.monotonic()), done=3)
    record = env.redis.hashes[sw.STATE_KEY]
    assert record["owner"] == "owner-1" and record["done"] == "3" and "heartbeat" in record


async def test_a_build_whose_record_vanishes_mid_build_leaves_no_record_and_frees_the_claim(env, monkeypatch):
    real_converge = sw._converge

    async def _vanish_then_converge(store, run, failed_ids):
        env.redis.hashes.pop(sw.STATE_KEY)
        return await real_converge(store, run, failed_ids)

    monkeypatch.setattr(sw, "_converge", _vanish_then_converge)
    await _run(env)
    assert sw.STATE_KEY not in env.redis.hashes, "a heartbeat or finish recreated the vanished record"
    assert not _overrides(env) and env.claims.holder() is None


async def test_a_force_close_of_a_record_that_vanished_writes_nothing(env):
    env.claims.hold("owner-1")
    await sw._finish(None, "failed", reason="force-closed", stale_owner="owner-1")
    assert sw.STATE_KEY not in env.redis.hashes
    assert env.claims.holder() is None


async def test_a_force_close_after_a_new_run_started_touches_neither_its_record_nor_its_claim(env, monkeypatch):
    """#20023: the stale read, then a new start_switch, then the force-close: the new run keeps both."""
    await sw._set_state(state="building", owner="old", model=MODEL, collection="c")
    stale = await sw.switch_status()
    assert stale["state"] == "stale"
    env.claims.hold("new")
    await sw._set_state(state="building", owner="new", model=MODEL, collection="c2")
    before = dict(env.redis.hashes[sw.STATE_KEY])
    real_status = sw.switch_status

    async def _read_before_the_start():
        return stale

    monkeypatch.setattr(sw, "switch_status", _read_before_the_start)
    assert await sw.request_switch_cancel(actor="admin") == "force_closed"
    monkeypatch.setattr(sw, "switch_status", real_status)
    assert env.redis.hashes[sw.STATE_KEY] == before, "the new run's record was overwritten"
    assert env.claims.holder() == "new", "the new run's claim was dropped"


async def test_the_owner_guard_script_on_a_real_lua_engine():
    import fakeredis

    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    assert await redis.eval(sw._SET_IF_OWNER_LUA, 1, "s", "me", "heartbeat", "t", "done", "4") == 0
    assert await redis.exists("s") == 0, "the vanished record came back"
    await redis.hset("s", mapping={"state": "building", "owner": "newer"})
    assert await redis.eval(sw._SET_IF_OWNER_LUA, 1, "s", "me", "state", "failed") == 0
    assert await redis.hgetall("s") == {"state": "building", "owner": "newer"}
    assert await redis.eval(sw._SET_IF_OWNER_LUA, 1, "s", "newer", "done", "4", "state", "settling") == 1
    assert await redis.hgetall("s") == {"state": "settling", "owner": "newer", "done": "4"}


async def test_the_force_close_script_reaches_an_ownerless_legacy_record_but_never_creates_one():
    import fakeredis

    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    assert await redis.eval(sw._SET_IF_OWNER_LUA, 1, "s", "", "state", "failed") == 0
    assert await redis.exists("s") == 0
    await redis.hset("s", mapping={"state": "building", "heartbeat": "t"})  # left by the pre-#20023 heartbeat
    assert await redis.eval(sw._SET_IF_OWNER_LUA, 1, "s", "", "state", "failed") == 1
    assert await redis.hget("s", "state") == "failed"


async def test_a_held_claim_with_no_record_is_orphaned_never_idle(env):
    """#21017: ``setdefault("state", "idle")`` ran before the claim check, hiding a running build."""
    env.claims.hold("owner-1")
    status = await sw.switch_status()
    assert status["state"] == sw.ORPHANED == "orphaned" and status["reason"]


async def test_a_free_claim_with_no_record_is_idle(env):
    assert await sw.switch_status() == {"failed_ids": [], "state": "idle"}


async def test_an_orphaned_claim_refuses_a_start_and_a_cancel_changes_nothing(env, monkeypatch):
    monkeypatch.setattr(sw, "fire_and_forget", lambda coro, name: coro.close())
    env.claims.hold("owner-1")
    with pytest.raises(sw.SwitchRefused, match="already running"):
        await sw.start_switch(shared._kb(), MODEL, actor="admin")
    assert await sw.request_switch_cancel(actor="admin") == sw.ORPHANED
    assert env.claims.holder() == "owner-1", "the orphaned claim is not ours to clear"
    assert sw.STATE_KEY not in env.redis.hashes
