# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A stale-cache reload that reaches a config reader on the same thread
must neither deadlock nor recurse (#18661).

The real chain is get_nested -> _reload_config -> load_configuration ->
defaults -> network_constants -> registry -> redis -> service registry ->
get. Each test runs the call in a daemon thread and joins with a deadline,
so a regression fails instead of hanging the suite.
"""

import asyncio
import threading
import time

from config.async_ops import AsyncOperationsMixin
from config.sync_ops import SyncOperationsMixin

DEADLINE_S = 5.0


class _ReentrantConfig(SyncOperationsMixin):
    """Minimal mixin host whose reload reads config on the same thread."""

    CACHE_DURATION = 60

    def __init__(self):
        self._sync_lock = None
        self._sync_reloading = False
        self._sync_cache_timestamp = None
        self._config = {"logging": {"file": "old"}}
        self.reloads = 0

    def _reload_config(self):
        self.reloads += 1
        # Re-entry, as the service registry does mid-reload.
        self.get("deployment_mode", "local")
        self.get_nested("logging.file")
        self._config = {"logging": {"file": "new"}}
        self._sync_cache_timestamp = 1e18


def _call_with_deadline(fn):
    result = {}

    def run():
        result["value"] = fn()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(DEADLINE_S)
    assert not t.is_alive(), "config call deadlocked on its own lock (#18661)"
    return result["value"]


def test_get_nested_with_a_stale_cache_survives_reentry_from_the_reload():
    cfg = _ReentrantConfig()
    assert _call_with_deadline(lambda: cfg.get_nested("logging.file")) == "new"
    assert cfg.reloads == 1


def test_get_with_a_stale_cache_survives_reentry_from_the_reload():
    cfg = _ReentrantConfig()
    assert _call_with_deadline(lambda: cfg.get("logging")) == {"file": "new"}
    assert cfg.reloads == 1


def test_explicit_reload_survives_reentry_and_clears_the_flag():
    cfg = _ReentrantConfig()
    _call_with_deadline(cfg.reload)
    assert cfg.reloads == 1
    assert cfg._sync_reloading is False


def test_a_failed_reload_clears_the_reentry_flag():
    cfg = _ReentrantConfig()

    def boom():
        raise RuntimeError("load failed")

    cfg._reload_config = boom
    try:
        cfg.reload()
    except RuntimeError:
        pass
    assert cfg._sync_reloading is False


class _ReentrantAsyncConfig(AsyncOperationsMixin, _ReentrantConfig):
    """The async main-config read shares the sync lock and guard (#18661)."""

    def __init__(self):
        super().__init__()
        self._async_lock = None


def test_async_main_load_reloads_once_when_the_reload_reenters():
    cfg = _ReentrantAsyncConfig()
    got = _call_with_deadline(lambda: asyncio.run(cfg.load_config_async("main")))
    assert got == {"logging": {"file": "new"}}
    assert cfg.reloads == 1


def test_the_loop_keeps_running_while_another_thread_holds_the_config_lock():
    """A reload in another thread delays the read, not every other coroutine (#18670)."""
    cfg = _ReentrantAsyncConfig()
    held, release = threading.Event(), threading.Event()

    def hold():
        with cfg._get_sync_lock():
            held.set()
            release.wait(DEADLINE_S)

    async def scenario():
        load = asyncio.create_task(cfg.load_config_async("main"))
        for _ in range(50):
            await asyncio.sleep(0)
        waited = not load.done()
        release.set()
        return waited, await load

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert held.wait(DEADLINE_S)
    began = time.monotonic()
    waited, got = _call_with_deadline(lambda: asyncio.run(scenario()))
    assert waited and got == {"logging": {"file": "new"}}
    assert time.monotonic() - began < DEADLINE_S, "the loop stood still until the holder gave up"


def test_two_threads_that_ask_first_get_the_same_lock():
    cfg = _ReentrantConfig()
    together = threading.Barrier(8)
    locks = []

    def ask():
        together.wait(DEADLINE_S)
        locks.append(cfg._get_sync_lock())

    threads = [threading.Thread(target=ask, daemon=True) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(DEADLINE_S)
    assert len(locks) == 8 and len({id(lock) for lock in locks}) == 1
