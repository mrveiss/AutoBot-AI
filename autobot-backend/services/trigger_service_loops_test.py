# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The channel triggers wait without holding the event loop, and fire on a published message."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from autobot_shared.eventually import eventually
from autobot_shared.testkit.fake_pubsub import QueuePubSub
from services import trigger_service
from services.trigger_service import TriggerDefinition, TriggerService, TriggerType

_LOOPS = [
    ("_pubsub_loop", TriggerType.REDIS_PUBSUB, {"channel": "orders"}, {"channel": "orders"}),
    ("_agent_event_loop", TriggerType.AGENT_EVENT, {"event_name": "done"}, {"event_name": "done"}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("loop_name,kind,config,stamp", _LOOPS, ids=["pubsub", "agent-event"])
async def test_a_message_fires_the_trigger_and_the_loop_stays_free(monkeypatch, loop_name, kind, config, stamp):
    pubsub = QueuePubSub()
    redis = SimpleNamespace(pubsub=lambda: pubsub)
    monkeypatch.setattr(trigger_service, "get_async_redis_client", AsyncMock(return_value=redis))
    tdef = TriggerDefinition("t1", kind, "wf-1", config, conditions=[], enabled=True, created_at="2026-01-01T00:00:00")
    service = TriggerService()
    # The first message meets a failed read: it fires nothing, and the loop goes on with the next one.
    service._read_trigger = AsyncMock(side_effect=[ConnectionError("Redis is away"), tdef])
    service.fire_trigger = AsyncMock()

    serving = asyncio.create_task(getattr(service, loop_name)(tdef))
    try:
        await eventually(lambda: pubsub.channels, watch=serving)
        pubsub.put(json.dumps({"n": 0}))  # from the event loop, which runs while the trigger waits
        pubsub.put(json.dumps({"n": 1}))
        await eventually(lambda: service.fire_trigger.await_count == 1, watch=serving)
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)

    payload = service.fire_trigger.await_args.args[1]
    assert payload["n"] == 1 and stamp.items() <= payload.items()
    assert not pubsub.subscribed, "the subscription is closed with the loop"


@pytest.mark.parametrize(
    "raw,data",
    [("[1, 2]", [1, 2]), ("7", 7), ('"go"', "go")],
    ids=["list", "number", "string"],
)
def test_json_that_is_not_an_object_is_the_payloads_data(raw, data):
    assert trigger_service._message_payload(raw, {"trigger_type": "redis_pubsub"}) == {
        "data": data,
        "trigger_type": "redis_pubsub",
    }
