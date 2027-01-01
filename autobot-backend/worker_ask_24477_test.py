# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One helper asks every worker over Redis and says when not all answered (#24477)."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from autobot_shared.eventually import eventually
from autobot_shared.worker_ask import WorkerReplies, ask_every_worker, close_subscription
from tests.helpers._fake_pubsub_redis import FakePubSub, FakeRedis

_CHANNEL = "test:ask"
_REPLY = "test:ask-ack:"


class _PubSub(FakePubSub):
    """Like redis-py, the asker's subscription yields a confirmation before any message."""

    async def subscribe(self, channel):
        await super().subscribe(channel)
        if channel.startswith(_REPLY):
            self._queue.put_nowait({"type": "subscribe", "channel": channel, "data": 1})
            if self._redis.fail_subscribe:
                raise ConnectionError("subscribe failed")


class _Redis(FakeRedis):
    """Records who listened for the answers when the request went out."""

    def __init__(self, *, fail_subscribe=False, fail_publish=False):
        super().__init__()
        self.fail_subscribe, self.fail_publish = fail_subscribe, fail_publish
        self.heard_at_publish: list[int] = []

    def pubsub(self):
        return _PubSub(self)

    async def publish(self, channel, data):
        if channel == _CHANNEL:
            self.heard_at_publish.append(self.listeners(_REPLY))
            if self.fail_publish:
                raise ConnectionError("publish failed")
        return await super().publish(channel, data)


async def _worker(redis, answer):
    """A listening worker: answers each request with *answer*, or stays silent when it is None."""
    pubsub = redis.pubsub()
    await pubsub.subscribe(_CHANNEL)

    async def _serve():
        async for message in pubsub.listen():
            request = json.loads(message["data"])
            if answer is not None:
                reply = {**answer, "asked": request}
                await redis.publish(_REPLY + request["request_id"], json.dumps(reply))

    return asyncio.create_task(_serve())


async def _ask(redis, answers, timeout=5.0):
    tasks = [await _worker(redis, answer) for answer in answers]
    try:
        return await ask_every_worker(redis, _CHANNEL, _REPLY, {"origin": "a"}, timeout=timeout, what="test")
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_all_answering_are_collected():
    redis = _Redis()

    replies = await _ask(redis, [{"n": 1}, {"n": 2}])

    assert replies.all_answered and replies.listening == 2
    assert sorted(a["n"] for a in replies.answers) == [1, 2]
    assert set(replies.answers[0]["asked"]) == {"request_id", "origin"}, "the request is the fields plus its id"
    assert redis.heard_at_publish == [1], "subscribed before publishing, or a fast answer is missed"
    assert redis.listeners(_REPLY) == 0, "no subscription is left behind"


@pytest.mark.asyncio
async def test_one_silent_worker_is_reported(caplog):
    replies = await _ask(_Redis(), [{"n": 1}, None], timeout=0.05)

    assert not replies.all_answered
    assert replies.listening == 2 and [a["n"] for a in replies.answers] == [1]
    assert "1 of 2 workers acked in time" in caplog.text


@pytest.mark.asyncio
async def test_nobody_listening_is_told_apart_from_an_answer():
    replies = await _ask(_Redis(), [])

    assert replies == WorkerReplies((), 0) and replies.all_answered


@pytest.mark.asyncio
async def test_without_redis_nothing_was_asked():
    replies = await ask_every_worker(None, _CHANNEL, _REPLY, {}, timeout=5.0, what="test")

    assert replies == WorkerReplies((), None) and not replies.all_answered


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["fail_subscribe", "fail_publish"])
async def test_a_redis_error_is_raised_and_leaves_no_listener(fault):
    redis = _Redis(**{fault: True})

    with pytest.raises(ConnectionError):
        await _ask(redis, [{"n": 1}])

    assert redis.listeners(_REPLY) == 0


@pytest.mark.asyncio
async def test_an_answer_that_is_not_json_is_raised_and_leaves_no_listener():
    redis = _Redis()
    worker = redis.pubsub()
    await worker.subscribe(_CHANNEL)

    async def _answer():
        async for message in worker.listen():
            await redis.publish(_REPLY + json.loads(message["data"])["request_id"], "not json")

    task = asyncio.create_task(_answer())
    try:
        with pytest.raises(json.JSONDecodeError):
            await ask_every_worker(redis, _CHANNEL, _REPLY, {}, timeout=5.0, what="test")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert redis.listeners(_REPLY) == 0


@pytest.mark.asyncio
async def test_a_cancelled_ask_leaves_no_listener():
    redis = _Redis()
    await redis.pubsub().subscribe(_CHANNEL)  # listening, never answers
    asking = asyncio.create_task(ask_every_worker(redis, _CHANNEL, _REPLY, {}, timeout=60.0, what="test"))
    await eventually(lambda: redis.heard_at_publish == [1], watch=asking)

    asking.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asking

    assert redis.listeners(_REPLY) == 0


@pytest.mark.asyncio
async def test_a_cancel_during_unsubscribe_still_closes():
    pubsub = SimpleNamespace(unsubscribe=AsyncMock(side_effect=asyncio.CancelledError), aclose=AsyncMock())

    with pytest.raises(asyncio.CancelledError):
        await close_subscription(pubsub, "channel", "test")

    pubsub.aclose.assert_awaited_once()
