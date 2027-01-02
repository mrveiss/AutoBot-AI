# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One helper asks every worker over Redis and says when not all answered (#24477)."""

import asyncio
import json

import pytest

from autobot_shared.eventually import eventually
from autobot_shared.redis_subscription import subscription_messages
from autobot_shared.worker_ask import LISTENER_FIELD, WorkerReplies, ask_every_worker
from tests.helpers._fake_pubsub_redis import FakePubSub, FakeRedis

_CHANNEL = "test:ask"
_REPLY = "test:ask-ack:"


class _PubSub(FakePubSub):
    """The stand-in, with the faults a test asks for."""

    _closing = False

    async def subscribe(self, channel):
        await super().subscribe(channel)
        if channel.startswith(_REPLY) and self._redis.fail_subscribe:
            raise ConnectionError("subscribe failed")

    async def unsubscribe(self, channel):
        if not self._closing:
            await asyncio.Event().wait()  # as redis-py waits for a reconnect while Redis is away
        await super().unsubscribe(channel)

    async def aclose(self):
        self._closing = True  # the stand-in's way to drop its channels
        await super().aclose()
        if self._redis.fail_close:
            raise ConnectionError("close failed")


class _Redis(FakeRedis):
    """Records who listened for the answers when the request went out."""

    def __init__(self, *, fail_subscribe=False, fail_publish=False, fail_close=False):
        super().__init__()
        self.fail_subscribe, self.fail_publish, self.fail_close = fail_subscribe, fail_publish, fail_close
        self.heard_at_publish: list[int] = []

    def pubsub(self):
        return _PubSub(self)

    async def publish(self, channel, data):
        if channel == _CHANNEL:
            self.heard_at_publish.append(self.listeners(_REPLY))
            if self.fail_publish:
                raise ConnectionError("publish failed")
        return await super().publish(channel, data)


async def _worker(redis, answer, times):
    """A listening worker: answers each request *times* times with *answer*, or stays silent when it is None."""
    pubsub = redis.pubsub()
    await pubsub.subscribe(_CHANNEL)

    async def _serve():
        async for message in subscription_messages(pubsub):
            if message["type"] != "message":
                continue
            request = json.loads(message["data"])
            if answer is not None:
                reply = {**answer, "asked": request}
                for _ in range(times):
                    await redis.publish(_REPLY + request["request_id"], json.dumps(reply))

    return asyncio.create_task(_serve())


async def _ask(redis, answers, timeout=5.0, *, fields=None, read=lambda answer: answer, times=1):
    tasks = [await _worker(redis, answer, times) for answer in answers]
    fields = fields or {"origin": "a"}
    try:
        return await ask_every_worker(redis, _CHANNEL, _REPLY, fields, read=read, timeout=timeout, what="test")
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
    replies = await ask_every_worker(None, _CHANNEL, _REPLY, {}, read=dict, timeout=5.0, what="test")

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
        async for message in subscription_messages(worker):
            if message["type"] == "message":
                await redis.publish(_REPLY + json.loads(message["data"])["request_id"], "not json")

    task = asyncio.create_task(_answer())
    try:
        with pytest.raises(json.JSONDecodeError):
            await ask_every_worker(redis, _CHANNEL, _REPLY, {}, read=dict, timeout=5.0, what="test")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert redis.listeners(_REPLY) == 0


@pytest.mark.asyncio
async def test_a_cancelled_ask_leaves_no_listener():
    redis = _Redis()
    await redis.pubsub().subscribe(_CHANNEL)  # listening, never answers
    asking = asyncio.create_task(ask_every_worker(redis, _CHANNEL, _REPLY, {}, read=dict, timeout=60.0, what="test"))
    await eventually(lambda: redis.heard_at_publish == [1], watch=asking)

    asking.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asking

    assert redis.listeners(_REPLY) == 0


@pytest.mark.asyncio
async def test_an_answer_that_arrives_twice_does_not_stand_in_for_a_silent_worker():
    replies = await _ask(_Redis(), [{"n": 1, LISTENER_FIELD: "one"}, None], timeout=0.05, times=2)

    assert replies.listening == 2 and [a["n"] for a in replies.answers] == [1]
    assert not replies.all_answered


@pytest.mark.asyncio
async def test_two_subscriptions_are_two_answers():
    replies = await _ask(_Redis(), [{"n": 1, LISTENER_FIELD: "one"}, {"n": 1, LISTENER_FIELD: "two"}], times=2)

    assert replies.all_answered and len(replies.answers) == 2


@pytest.mark.asyncio
async def test_an_answer_the_caller_cannot_read_is_raised_without_waiting_for_the_others():
    redis = _Redis()

    async with asyncio.timeout(5):
        with pytest.raises(KeyError):
            await _ask(redis, [{"n": 1}, None], timeout=60.0, read=lambda answer: answer["cancelled"])

    assert redis.listeners(_REPLY) == 0


@pytest.mark.asyncio
async def test_a_field_of_the_caller_does_not_replace_the_request_id():
    replies = await _ask(_Redis(), [{"n": 1}], timeout=0.5, fields={"request_id": "other"})

    assert replies.all_answered


@pytest.mark.asyncio
async def test_closing_sends_no_further_command_and_its_failure_keeps_the_answers():
    async with asyncio.timeout(5):  # the stand-in's unsubscribe never ends by itself
        replies = await _ask(_Redis(fail_close=True), [{"n": 1}])

    assert replies.all_answered and [a["n"] for a in replies.answers] == [1]
