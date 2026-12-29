# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the synchronous pricing cache mirror (#16230, #16316).

Exercises the module's own logic directly rather than through
``PricingCacheScheduler``'s asyncio poll loop, which is
``PollLoopScheduler``'s responsibility and already covered by
``autobot_shared/poll_loop_scheduler_test.py`` and its concrete-subclass sibling
suites (e.g. ``community_cluster_scheduler_test.py``). What is specific to
this module -- and therefore what needs its own coverage -- is: the cold/
populated/stale three-state snapshot, and that a failed refresh cannot make
pricing look fresh (the property #16233's guard also checks for, per its
AC3).
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, patch

import pytest

from llm_shared.pricing import sync_cache
from llm_shared.pricing.sources import ModelPricing

_PRICE = ModelPricing(provider="anthropic", model_id="claude-sonnet-4-0", input_per_1m=3.0, output_per_1m=15.0)


@pytest.fixture(autouse=True)
def _cold_cache():
    """Every test starts from the never-populated state and leaves it that way."""
    sync_cache._reset_for_tests()
    yield
    sync_cache._reset_for_tests()


def _populate(prices: dict[str, ModelPricing], age_s: float = 0.0) -> None:
    """Set `_snapshot` directly, `age_s` seconds old, bypassing Redis and the scheduler."""
    sync_cache._snapshot = sync_cache._Snapshot(prices=prices, fetched_at=time.monotonic() - age_s)


# --- cold cache ---------------------------------------------------------


def test_get_cached_price_raises_cold_when_never_populated():
    with pytest.raises(sync_cache.PricingCacheCold):
        sync_cache.get_cached_price("claude-sonnet-4-0")


def test_get_cached_snapshot_raises_cold_when_never_populated():
    with pytest.raises(sync_cache.PricingCacheCold):
        sync_cache.get_cached_snapshot()


def test_is_snapshot_populated_false_when_cold():
    assert sync_cache.is_snapshot_populated() is False


# --- populated and fresh -------------------------------------------------


def test_get_cached_price_returns_the_priced_model():
    _populate({"claude-sonnet-4-0": _PRICE})
    assert sync_cache.get_cached_price("claude-sonnet-4-0") is _PRICE


def test_get_cached_price_is_case_insensitive_on_the_key():
    _populate({"claude-sonnet-4-0": _PRICE})
    assert sync_cache.get_cached_price("Claude-Sonnet-4-0") is _PRICE


def test_get_cached_price_returns_none_for_a_model_not_in_the_catalogue():
    _populate({"claude-sonnet-4-0": _PRICE})
    assert sync_cache.get_cached_price("some-unpriced-model") is None


def test_get_cached_snapshot_returns_the_whole_dict():
    prices = {"claude-sonnet-4-0": _PRICE}
    _populate(prices)
    assert sync_cache.get_cached_snapshot() is prices


def test_is_snapshot_populated_true_once_populated():
    _populate({})
    assert sync_cache.is_snapshot_populated() is True


# --- populated and stale --------------------------------------------------


def test_get_cached_price_raises_stale_past_the_freshness_bound(monkeypatch):
    monkeypatch.setattr(sync_cache, "MAX_SNAPSHOT_AGE_S", 10)
    _populate({"claude-sonnet-4-0": _PRICE}, age_s=11)

    with pytest.raises(sync_cache.PricingCacheStale):
        sync_cache.get_cached_price("claude-sonnet-4-0")


def test_pricing_cache_stale_is_a_pricing_cache_cold():
    """A caller that only catches `PricingCacheCold` (budget.py) must still refuse.

    #16316's rule is that "cannot compute a trustworthy price" always refuses
    rather than falling through to a guess -- staleness reaching an existing
    ``except PricingCacheCold`` unnoticed would silently reopen that hole.
    """
    assert issubclass(sync_cache.PricingCacheStale, sync_cache.PricingCacheCold)


def test_get_cached_price_within_the_freshness_bound_still_succeeds(monkeypatch):
    monkeypatch.setattr(sync_cache, "MAX_SNAPSHOT_AGE_S", 10)
    _populate({"claude-sonnet-4-0": _PRICE}, age_s=1)

    assert sync_cache.get_cached_price("claude-sonnet-4-0") is _PRICE


def test_get_cached_snapshot_also_refuses_once_stale(monkeypatch):
    monkeypatch.setattr(sync_cache, "MAX_SNAPSHOT_AGE_S", 10)
    _populate({"claude-sonnet-4-0": _PRICE}, age_s=11)

    with pytest.raises(sync_cache.PricingCacheStale):
        sync_cache.get_cached_snapshot()


def test_is_snapshot_populated_stays_true_when_stale():
    """Staleness is `get_cached_price`'s concern, not `is_snapshot_populated`'s."""
    _populate({}, age_s=10_000_000)
    assert sync_cache.is_snapshot_populated() is True


# --- refresh_snapshot ------------------------------------------------------


@pytest.mark.asyncio
async def test_refresh_snapshot_populates_from_the_redis_store():
    store = AsyncMock()
    store.get_all_by_model.return_value = {"claude-sonnet-4-0": _PRICE}

    with patch("llm_shared.pricing.redis_store.PricingRedisStore", return_value=store):
        count = await sync_cache.refresh_snapshot()

    assert count == 1
    assert sync_cache.get_cached_price("claude-sonnet-4-0") is _PRICE


@pytest.mark.asyncio
async def test_refresh_snapshot_replaces_a_stale_snapshot_with_a_fresh_one(monkeypatch):
    monkeypatch.setattr(sync_cache, "MAX_SNAPSHOT_AGE_S", 10)
    _populate({"old-model": _PRICE}, age_s=100)

    store = AsyncMock()
    store.get_all_by_model.return_value = {"claude-sonnet-4-0": _PRICE}
    with patch("llm_shared.pricing.redis_store.PricingRedisStore", return_value=store):
        await sync_cache.refresh_snapshot()

    assert sync_cache.get_cached_price("old-model") is None
    assert sync_cache.get_cached_price("claude-sonnet-4-0") is _PRICE


# `PricingCacheScheduler`'s own test moved to `sync_cache_scheduler_test.py`
# (#16230): it is the only test here that touches `autobot_shared.poll_loop_scheduler`, and
# importing it took this whole file down at collect time below Python 3.11 --
# including the 14 tests that need nothing of the sort.


# --- refresh_if_cold: an async caller that cannot come back (#24192) ------


def _store_answering(answer) -> tuple:
    """Stand in for the Redis store; returns (patcher, the awaited mock)."""
    fails_or_runs = callable(answer) or isinstance(answer, Exception)
    read = AsyncMock(side_effect=answer) if fails_or_runs else AsyncMock(return_value=answer)
    store = type("Store", (), {"get_all_by_model": read})
    return patch("llm_shared.pricing.redis_store.PricingRedisStore", return_value=store), read


@pytest.mark.asyncio
async def test_two_callers_on_a_cold_cache_share_one_read():
    patcher, read = _store_answering({"claude-sonnet-4-0": _PRICE})
    with patcher:
        await asyncio.gather(sync_cache.refresh_if_cold(), sync_cache.refresh_if_cold())
    assert read.await_count == 1
    assert sync_cache.get_cached_price("claude-sonnet-4-0") is _PRICE


@pytest.mark.asyncio
async def test_a_slow_read_does_not_replace_the_list_of_a_later_one():
    begun, release = asyncio.Event(), asyncio.Event()

    async def _slow():
        begun.set()
        await release.wait()
        return {}

    patcher, _ = _store_answering(_slow)
    with patcher:
        slow = asyncio.create_task(sync_cache.refresh_snapshot())
        await begun.wait()
    _populate({"claude-sonnet-4-0": _PRICE}, age_s=-1.0)
    release.set()
    await slow
    assert sync_cache.get_cached_price("claude-sonnet-4-0") is _PRICE


@pytest.mark.asyncio
async def test_a_usable_price_list_is_not_read_again():
    _populate({"claude-sonnet-4-0": _PRICE})
    patcher, read = _store_answering({})
    with patcher:
        await sync_cache.refresh_if_cold()
    read.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_store_that_fails_leaves_the_cache_cold_and_the_next_call_reads_again():
    patcher, _ = _store_answering(ConnectionError("redis down"))
    with patcher:
        await sync_cache.refresh_if_cold()
    with pytest.raises(sync_cache.PricingCacheCold):
        sync_cache.get_cached_price("claude-sonnet-4-0")

    patcher, _ = _store_answering({"claude-sonnet-4-0": _PRICE})
    with patcher:
        await sync_cache.refresh_if_cold()
    assert sync_cache.get_cached_price("claude-sonnet-4-0") is _PRICE


@pytest.mark.asyncio
async def test_a_store_that_never_answers_holds_the_caller_only_for_the_bound(monkeypatch):
    never = asyncio.Event()

    async def _hang():
        await never.wait()
        return {}

    monkeypatch.setattr(sync_cache, "FIRST_REFRESH_TIMEOUT_S", 0.1)
    patcher, _ = _store_answering(_hang)
    with patcher:
        await sync_cache.refresh_if_cold()
        assert sync_cache.is_snapshot_populated() is False
        read = sync_cache._cold_reads.live("snapshot")
        never.set()
        await read
