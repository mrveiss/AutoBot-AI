# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Session token counters must read back what add_message_tokens wrote (#13274).

``SessionTokenTracker`` writes with ``hincrby(key, "total_tokens", n)`` — ``str``
field names — and reads with the shared async client, which is
``decode_responses=True``. ``hgetall`` therefore returns a ``str``-keyed dict.

``get_session_usage`` probed it with bytes literals::

    "total_tokens": int(data.get(b"total_tokens", 0)),

Every lookup missed, ``int(0)`` returned 0, and nothing raised. The tracker
reported zero usage for every session no matter how many tokens were recorded,
so any consumer of these counters saw a permanently empty session.
"""

import pytest

from chat_history.session_token_tracker import _TOKEN_TRACKER_KEY_PREFIX, SessionTokenTracker
from testkit.fake_redis_pipeline import FakeAsyncPipeline


@pytest.fixture(autouse=True)
def _unguarded_writes(monkeypatch):
    """These tests fake the pipeline itself; the tombstone guard has its own tests (#23333)."""

    async def passthrough(redis, _session_id, queue):
        pipe = redis.pipeline()
        queue(pipe)
        await pipe.execute()
        return True

    monkeypatch.setattr("chat_history.session_token_tracker.run_unless_deleted", passthrough)


SESSION = "session-abc"
SESSION_KEY = f"{_TOKEN_TRACKER_KEY_PREFIX}{SESSION}"


class _FakeAsyncRedis:
    """Dict-backed stand-in returning decoded (str) hash field names."""

    def __init__(self, hashes=None, decoded=True):
        self._hashes = dict(hashes or {})
        self._decoded = decoded

    def pipeline(self):
        return FakeAsyncPipeline(self)

    async def hincrby(self, key, field, amount):
        self._hashes.setdefault(key, {})
        self._hashes[key][field] = int(self._hashes[key].get(field, 0)) + amount

    async def hset(self, key, field, value):
        self._hashes.setdefault(key, {})
        self._hashes[key][field] = int(value)

    async def expire(self, key, ttl):
        return True

    async def hgetall(self, key):
        raw = self._hashes.get(key, {})
        if self._decoded:
            return {str(k): str(v) for k, v in raw.items()}
        # Field names stay str; only the values arrive as bytes.
        return {str(k): str(v).encode() for k, v in raw.items()}


def _tracker(redis):
    tracker = SessionTokenTracker()
    tracker.redis = redis
    return tracker


@pytest.mark.asyncio
async def test_stored_counters_are_returned():
    """The live configuration. Pre-fix every counter read back 0."""
    tracker = _tracker(
        _FakeAsyncRedis(
            {
                SESSION_KEY: {
                    "total_tokens": 1500,
                    "prompt_tokens": 900,
                    "completion_tokens": 600,
                    "message_count": 7,
                }
            }
        )
    )

    usage = await tracker.get_session_usage(SESSION)

    assert usage == {
        "total_tokens": 1500,
        "prompt_tokens": 900,
        "completion_tokens": 600,
        "message_count": 7,
        "active_tokens": 1500,  # a counter written before active_tokens existed: its spend is the best it has
    }


@pytest.mark.asyncio
async def test_write_then_read_round_trips():
    """Drive the real writer, then the real reader, over one shared hash."""
    redis = _FakeAsyncRedis()
    tracker = _tracker(redis)

    await tracker.add_message_tokens(SESSION, prompt_tokens=120, completion_tokens=80)
    await tracker.add_message_tokens(SESSION, prompt_tokens=30, completion_tokens=20)

    usage = await tracker.get_session_usage(SESSION)

    assert usage["total_tokens"] == 250, "hincrby wrote str fields the reader could not see"
    assert usage["prompt_tokens"] == 150
    assert usage["completion_tokens"] == 100
    assert usage["message_count"] == 2


@pytest.mark.asyncio
async def test_bytes_values_still_work():
    """``decode_redis_value`` keeps handling a bytes counter value."""
    redis = _FakeAsyncRedis(decoded=False)
    tracker = _tracker(redis)

    await tracker.add_message_tokens(SESSION, prompt_tokens=10, completion_tokens=5)

    usage = await tracker.get_session_usage(SESSION)

    assert usage["total_tokens"] == 15
    assert usage["message_count"] == 1


@pytest.mark.asyncio
async def test_unknown_session_returns_zeros():
    """The one case that looked correct before the fix must still work."""
    tracker = _tracker(_FakeAsyncRedis())

    usage = await tracker.get_session_usage("never-seen")

    assert usage == {
        "total_tokens": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "message_count": 0,
        "active_tokens": 0,
    }


@pytest.mark.asyncio
async def test_active_tokens_follow_the_latest_turn_not_the_running_total():
    """#17802: the same-size prompt sent repeatedly leaves the meter where it was; spend still accumulates."""
    tracker = _tracker(_FakeAsyncRedis())

    for _ in range(5):
        await tracker.add_message_tokens(SESSION, prompt_tokens=2000, completion_tokens=0)
    usage = await tracker.get_session_usage(SESSION)

    assert usage["active_tokens"] == 2000
    assert usage["total_tokens"] == 10000, "cumulative spend must stay available under its own field"


@pytest.mark.asyncio
async def test_active_tokens_grow_with_a_growing_conversation():
    tracker = _tracker(_FakeAsyncRedis())

    await tracker.add_message_tokens(SESSION, prompt_tokens=1000, completion_tokens=200)
    first = (await tracker.get_session_usage(SESSION))["active_tokens"]
    await tracker.add_message_tokens(SESSION, prompt_tokens=1400, completion_tokens=200)
    second = (await tracker.get_session_usage(SESSION))["active_tokens"]

    assert (first, second) == (1200, 1600)


@pytest.mark.asyncio
async def test_seed_session_sets_the_context_held_to_the_sum_of_retained_messages():
    tracker = _tracker(_FakeAsyncRedis())

    await tracker.seed_session(SESSION, [30, 50, 20])
    usage = await tracker.get_session_usage(SESSION)

    assert usage["active_tokens"] == 100
    assert usage["message_count"] == 3
