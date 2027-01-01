# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One helper asks every worker over Redis and says when not all answered (#24477)."""

import asyncio
import json

import pytest

from autobot_shared.worker_ask import WorkerReplies, ask_every_worker
from tests.helpers._fake_pubsub_redis import FakeRedis

_CHANNEL = "test:ask"
_REPLY = "test:ask-ack:"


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
    redis = FakeRedis()

    replies = await _ask(redis, [{"n": 1}, {"n": 2}])

    assert replies.all_answered and replies.listening == 2
    assert sorted(a["n"] for a in replies.answers) == [1, 2]
    assert set(replies.answers[0]["asked"]) == {"request_id", "origin"}, "the request is the fields plus its id"
    assert redis.listeners(_REPLY) == 0, "no subscription is left behind"


@pytest.mark.asyncio
async def test_one_silent_worker_is_reported(caplog):
    replies = await _ask(FakeRedis(), [{"n": 1}, None], timeout=0.05)

    assert not replies.all_answered
    assert replies.listening == 2 and [a["n"] for a in replies.answers] == [1]
    assert "1 of 2 workers acked in time" in caplog.text


@pytest.mark.asyncio
async def test_nobody_listening_is_told_apart_from_an_answer():
    replies = await _ask(FakeRedis(), [])

    assert replies == WorkerReplies((), 0) and replies.all_answered


@pytest.mark.asyncio
async def test_without_redis_nothing_was_asked():
    replies = await ask_every_worker(None, _CHANNEL, _REPLY, {}, timeout=5.0, what="test")

    assert replies == WorkerReplies((), None) and not replies.all_answered
