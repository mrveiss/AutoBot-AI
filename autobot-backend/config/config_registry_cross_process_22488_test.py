# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A config clear reaches every process, and ``get`` never waits for Redis on an event loop (#22488, #18998).

A second process is a second module object of ``config/registry.py`` over the same fake Redis: it has
its own class, cache and epoch, which is what a worker has.
"""

import asyncio
import importlib.util
import os
import threading
import time
from unittest.mock import patch

import pytest

from autobot_shared import redis_client, ssot_config
from config import registry as registry_module

_EPOCH = f"{registry_module.REDIS_CONFIG_PREFIX}{registry_module.EPOCH_KEY}"
_WAIT = 5.0


class _Redis:
    """A sync client that records which thread each GET ran on, and an async view of the same store."""

    def __init__(self):
        self.store: dict = {}
        self.threads: list = []
        self.down = False

    def get(self, key):
        self.threads.append(threading.current_thread())
        if self.down:
            raise ConnectionError("down")
        return self.store.get(key)

    async def aget(self, key):
        return self.store.get(key)

    async def aset(self, key, value):
        if self.down:
            raise ConnectionError("down")
        self.store[key] = value


class _AsyncView:
    def __init__(self, backing):
        self.get = backing.aget
        self.set = backing.aset


class _Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def _process(backing, clock):
    spec = importlib.util.spec_from_file_location("_registry_process", registry_module.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._now = clock
    module.ConfigRegistry._redis_client = backing
    return module


@pytest.fixture
def world(monkeypatch):
    """``(redis, clock, this process, another process)``."""
    backing, clock = _Redis(), _Clock()

    async def _client(database="main", decode_responses=None):
        return _AsyncView(backing)

    monkeypatch.setattr(redis_client, "get_async_redis_client", _client)
    monkeypatch.setattr(redis_client, "get_redis_client", lambda database="main": backing)
    with patch.dict(os.environ, {}, clear=True):
        yield backing, clock, _process(backing, clock), _process(backing, clock)
    ssot_config.get_config.cache_clear()  # what the emptied environment may have cached (#19326)


def _past_the_check(clock, module):
    clock.t += module.EPOCH_CHECK_SECONDS + 0.1
    assert module.EPOCH_CHECK_SECONDS + 0.1 < module.CACHE_TTL_SECONDS, "the TTL would hide what is tested"


def _put(backing, key, value):
    backing.store[f"{registry_module.REDIS_CONFIG_PREFIX}{key}"] = value


def _get_on_loop(module, key, default="default"):
    """What a request handler of a started server gets from the sync accessor."""

    async def read():
        return module.ConfigRegistry.get(key, default)

    module.ConfigRegistry._serving = True
    return asyncio.run(read())


async def _aget(module, key):
    return await module.ConfigRegistry.aget(key)


@pytest.mark.parametrize("cached", ["old", None], ids=["value", "miss"])
def test_a_clear_in_one_process_is_observed_by_another(world, cached):
    backing, clock, here, there = world
    if cached is not None:
        _put(backing, "a.key", cached)
    assert there.ConfigRegistry.get("a.key") == cached
    _put(backing, "a.key", "new")
    _past_the_check(clock, there)
    assert there.ConfigRegistry.get("a.key") == cached, "nothing was cleared, so the TTL still holds"

    assert asyncio.run(here.ConfigRegistry.invalidate_all_processes()) is True
    _past_the_check(clock, there)
    assert there.ConfigRegistry.get("a.key") == "new"


def test_aget_observes_the_clear_too(world):
    backing, clock, here, there = world
    _put(backing, "a.key", "old")
    assert asyncio.run(_aget(there, "a.key")) == "old"
    _put(backing, "a.key", "new")
    asyncio.run(here.ConfigRegistry.invalidate_all_processes())
    _past_the_check(clock, there)
    assert asyncio.run(_aget(there, "a.key")) == "new"


def test_a_clear_redis_did_not_take_is_reported_and_still_clears_this_process(world):
    backing, _clock, here, _there = world
    _put(backing, "a.key", "old")
    here.ConfigRegistry.get("a.key")
    backing.down = True
    assert asyncio.run(here.ConfigRegistry.invalidate_all_processes()) is False
    assert here.ConfigRegistry.cache_size() == 0 and _EPOCH not in backing.store


def test_an_unreadable_epoch_keeps_the_cached_values(world):
    backing, clock, _here, there = world
    _put(backing, "a.key", "v")
    there.ConfigRegistry.get("a.key")
    backing.down = True
    _past_the_check(clock, there)
    assert there.ConfigRegistry.get("a.key") == "v"


def test_get_on_an_event_loop_reads_redis_on_another_thread(world):
    """The first read answers with the default at once; the value Redis holds is there on the next."""
    backing, _clock, here, _there = world
    _put(backing, "a.key", "from-redis")

    assert _get_on_loop(here, "a.key") == "default"
    assert here.ConfigRegistry._refresher.wait_idle(_WAIT)
    assert _get_on_loop(here, "a.key") == "from-redis"
    assert backing.threads and threading.current_thread() not in backing.threads


def test_an_expired_value_is_served_on_the_loop_while_it_is_refreshed(world):
    backing, clock, here, _there = world
    _put(backing, "a.key", "old")
    here.ConfigRegistry.get("a.key")
    _put(backing, "a.key", "new")
    clock.t += here.CACHE_TTL_SECONDS + 1

    assert _get_on_loop(here, "a.key") == "old"
    assert here.ConfigRegistry._refresher.wait_idle(_WAIT)
    assert _get_on_loop(here, "a.key") == "new"


def test_a_deleted_key_does_not_come_back_on_the_loop(world):
    """A miss forgets the old value; kept, the loop would serve it again once the miss expired."""
    backing, clock, here, _there = world
    _put(backing, "a.key", "old")
    here.ConfigRegistry.get("a.key")
    backing.store.clear()
    for _ in range(2):
        clock.t += here.CACHE_TTL_SECONDS + 1
        assert here.ConfigRegistry.get("a.key", "default") == "default"
    clock.t += here.CACHE_TTL_SECONDS + 1
    assert _get_on_loop(here, "a.key") == "default"


def test_the_loop_goes_from_the_old_value_to_the_new_one_after_a_clear(world):
    backing, clock, here, there = world
    _put(backing, "a.key", "old")
    there.ConfigRegistry.get("a.key")
    _put(backing, "a.key", "new")
    asyncio.run(here.ConfigRegistry.invalidate_all_processes())
    _past_the_check(clock, there)
    assert _get_on_loop(there, "a.key") == "old", "the read that notices the clear does not wait for Redis"
    assert there.ConfigRegistry._refresher.wait_idle(_WAIT)
    assert _get_on_loop(there, "a.key") == "new"


@pytest.mark.parametrize("detector", ["aget", "a get off the loop"])
def test_a_clear_noticed_through_one_key_ends_the_use_of_every_other(world, detector):
    backing, clock, here, there = world
    for key in ("x.key", "y.key"):
        _put(backing, key, "old")
        there.ConfigRegistry.get(key)
        _put(backing, key, "new")
    asyncio.run(here.ConfigRegistry.invalidate_all_processes())
    _past_the_check(clock, there)
    there.ConfigRegistry._serving = True

    noticed = asyncio.run(_aget(there, "y.key")) if detector == "aget" else there.ConfigRegistry.get("y.key")
    assert noticed == "new"
    assert there.ConfigRegistry._refresher.wait_idle(_WAIT)
    assert _get_on_loop(there, "x.key") == "new"


def test_a_failed_async_connect_does_not_turn_loop_reads_into_defaults(world):
    """The backoff is about dialling; the sync client this process has still works."""
    backing, clock, here, _there = world
    _put(backing, "a.key", "from-redis")
    here.ConfigRegistry.get("a.key")
    clock.t += here.CACHE_TTL_SECONDS + 1
    here.ConfigRegistry._redis_retry_after = time.monotonic() + 60
    assert _get_on_loop(here, "a.key") == "from-redis"


def test_the_clearing_process_has_the_new_value_at_once(world):
    backing, _clock, here, _there = world
    _put(backing, "a.key", "old")
    here.ConfigRegistry.get("a.key")
    _put(backing, "a.key", "new")
    asyncio.run(here.ConfigRegistry.invalidate_all_processes())
    assert _get_on_loop(here, "a.key") == "new"


def test_until_the_server_starts_a_read_on_the_loop_gets_the_redis_value(world):
    """A module-level constant, or a router built once, keeps what it first reads."""
    backing, _clock, here, _there = world
    _put(backing, "port.browser", "4711")
    _put(backing, "llm.tiered_routing", "{}")

    async def start():
        before = here.ConfigRegistry.get("port.browser")
        here.ConfigRegistry.clear_cache()
        await here.ConfigRegistry.start_serving()
        return before, here.ConfigRegistry.get("port.browser"), here.ConfigRegistry.get("llm.tiered_routing")

    assert asyncio.run(start()) == ("4711", "4711", "{}")
    assert here.ConfigRegistry._serving is True


def test_a_redis_that_hangs_does_not_hold_the_start_up(world, monkeypatch):
    backing, _clock, here, _there = world
    release, returned = threading.Event(), threading.Event()

    def hang(key):
        if key.removeprefix(registry_module.REDIS_CONFIG_PREFIX) in (here.EPOCH_KEY, *here._ROUTING_KEYS):
            return "{}"
        release.wait(_WAIT)
        returned.set()
        release.set()  # a regression then fails after one wait, not after one per key

    monkeypatch.setattr(here, "REDIS_ACQUIRE_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(backing, "get", hang)

    async def start():
        await here.ConfigRegistry.start_serving()
        started_while_hanging = not returned.is_set()
        release.set()  # before the loop closes: closing waits for the worker thread
        return started_while_hanging

    assert asyncio.run(start()) is True
    assert here.ConfigRegistry._serving is True


def test_the_start_waits_for_the_routing_keys_whatever_the_limit(world, monkeypatch):
    """A router is built once from them, so a server started without them would keep the defaults."""
    backing, _clock, here, _there = world
    monkeypatch.setattr(here, "REDIS_ACQUIRE_TIMEOUT_SECONDS", 0.01)

    def slow(key):
        time.sleep(0.05)
        return "from-redis"

    monkeypatch.setattr(backing, "get", slow)

    async def start():
        await here.ConfigRegistry.start_serving()
        return [here.ConfigRegistry.get(key) for key in here._ROUTING_KEYS]

    monkeypatch.setattr("config.registry_defaults.REGISTRY_DEFAULTS", {})
    assert asyncio.run(start()) == ["from-redis", "from-redis"]


def test_the_startup_read_stops_at_the_first_failure(world):
    backing, _clock, here, _there = world
    backing.down = True
    asyncio.run(here.ConfigRegistry.start_serving())
    assert len(backing.threads) == 1, "each further key would cost one more socket timeout"
    assert here.ConfigRegistry._serving is True


def test_the_startup_read_ends_with_its_limit_when_redis_is_slow_but_answers(world, monkeypatch):
    """A shutdown waits for the worker thread, so it must not go on through every key."""
    from config.registry_defaults import REGISTRY_DEFAULTS

    backing, _clock, here, _there = world
    read = []

    def slow(key):
        read.append(key)
        time.sleep(0.05)

    monkeypatch.setattr(here, "REDIS_ACQUIRE_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(backing, "get", slow)
    asyncio.run(here.ConfigRegistry.start_serving())  # returns when the worker thread has ended
    assert len(read) < len(REGISTRY_DEFAULTS)


def test_a_clear_from_before_the_start_does_not_end_the_use_of_the_startup_values(world):
    backing, clock, here, _there = world
    backing.store[_EPOCH] = "an-earlier-clear"
    _put(backing, "llm.tiered_routing", "{}")
    asyncio.run(here.ConfigRegistry.start_serving())
    _past_the_check(clock, here)
    reads = len(backing.threads)
    assert _get_on_loop(here, "llm.tiered_routing") == "{}"
    assert here.ConfigRegistry._refresher.wait_idle(_WAIT)
    assert len(backing.threads) == reads + 1, "only the epoch is read again"


def test_the_start_reads_again_what_was_cached_before_a_clear(world):
    """Also a key without a registry default, which only this process knows."""
    backing, _clock, here, _there = world
    _put(backing, "a.key", "old")
    assert here.ConfigRegistry.get("a.key") == "old"
    _put(backing, "a.key", "new")
    backing.store[_EPOCH] = "a-clear"
    asyncio.run(here.ConfigRegistry.start_serving())
    assert _get_on_loop(here, "a.key") == "new"


def test_the_start_reads_each_key_once_and_the_ones_that_need_it_first(world, monkeypatch):
    backing, clock, here, _there = world
    for key in ("old.key", "fresh.key", *here._ROUTING_KEYS):
        _put(backing, key, "{}")
    here.ConfigRegistry.get("old.key")
    clock.t += here.CACHE_TTL_SECONDS + 1
    here.ConfigRegistry.get("fresh.key")
    here.ConfigRegistry.get("absent.key")  # a miss that is still remembered
    monkeypatch.setattr(
        "config.registry_defaults.REGISTRY_DEFAULTS",
        dict.fromkeys(("fresh.key", "absent.key", "unread.key", "old.key", *here._ROUTING_KEYS), "default"),
    )
    read, answer = [], backing.get

    def record(key):
        read.append(key.removeprefix(registry_module.REDIS_CONFIG_PREFIX))
        return answer(key)

    monkeypatch.setattr(backing, "get", record)
    asyncio.run(here.ConfigRegistry.start_serving())
    assert read == [here.EPOCH_KEY, *here._ROUTING_KEYS, "old.key", "unread.key", "fresh.key", "absent.key"]


def test_a_value_the_start_did_not_reach_is_served_until_it_is_read(world, monkeypatch):
    """Any earlier clear left an epoch in Redis: seeing it for the first time must not cost the values."""
    backing, _clock, here, _there = world
    _put(backing, "a.key", "old")
    assert here.ConfigRegistry.get("a.key") == "old"
    _put(backing, "a.key", "new")
    backing.store[_EPOCH] = "a-clear"
    release, answer = threading.Event(), backing.get

    def slow(key):
        if key.removeprefix(registry_module.REDIS_CONFIG_PREFIX) not in (here.EPOCH_KEY, *here._ROUTING_KEYS):
            release.wait(_WAIT)
        return answer(key)

    monkeypatch.setattr(here, "REDIS_ACQUIRE_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(backing, "get", slow)

    async def start():
        await here.ConfigRegistry.start_serving()
        first = here.ConfigRegistry.get("a.key", "default")
        release.set()  # before the loop closes: closing waits for the worker thread
        return first

    assert asyncio.run(start()) == "old"
    assert here.ConfigRegistry._refresher.wait_idle(_WAIT)
    assert _get_on_loop(here, "a.key") == "new"


def test_a_forked_child_does_not_inherit_a_held_lock(world):
    _backing, _clock, here, _there = world
    held = here.ConfigRegistry._lock, here.ConfigRegistry._connect_lock, here.ConfigRegistry._refresher._lock
    here.ConfigRegistry._serving = True
    here.ConfigRegistry._reset_after_fork()
    now = here.ConfigRegistry._lock, here.ConfigRegistry._connect_lock, here.ConfigRegistry._refresher._lock
    assert all(new is not old for new, old in zip(now, held, strict=True))
    assert here.ConfigRegistry._serving is False


def test_the_loop_does_not_wait_for_a_background_connect(world, monkeypatch):
    """The dial holds its own lock: under the cache lock, this read would wait for it."""
    backing, _clock, here, _there = world
    here.ConfigRegistry._redis_client = None
    here.ConfigRegistry._serving = True
    dialling, release, dialled = threading.Event(), threading.Event(), threading.Event()

    def slow_dial(database="main"):
        dialling.set()
        release.wait(_WAIT)
        dialled.set()
        return backing

    monkeypatch.setattr(redis_client, "get_redis_client", slow_dial)

    async def read():
        here.ConfigRegistry.get("a.key", "d")
        assert dialling.wait(_WAIT)
        value = here.ConfigRegistry.get("b.key", "d")
        return value, dialled.is_set()

    try:
        assert asyncio.run(read()) == ("d", False), "the read came back only after the dial had ended"
    finally:
        release.set()
    assert here.ConfigRegistry._refresher.wait_idle(_WAIT)


def test_a_read_that_began_before_a_clear_is_not_cached_after_it(world):
    _backing, _clock, here, _there = world

    def cleared_meanwhile(key):
        here.ConfigRegistry.clear_cache()
        return "old"

    with patch.object(here.ConfigRegistry, "_fetch_from_redis", side_effect=cleared_meanwhile):
        assert here.ConfigRegistry.get("a.key") == "old"
    assert here.ConfigRegistry.cache_size() == 0
