# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Redis write sequences of the event stream manager, extracted so each method stays small (#23255)."""

from typing import Any

from events.stream_config import EventStreamConfig
from events.task_index import drop_task_index, index_task_event
from events.types import AgentEvent


async def write_stream_event(redis_client: Any, config: EventStreamConfig, event: AgentEvent, event_json: str) -> None:
    """Store *event* in its hash, the main stream, its task stream and index, then publish it for subscribers."""
    event_key = f"{config.event_hash_prefix}{event.event_id}"
    await redis_client.hset(event_key, mapping={"data": event_json})
    await redis_client.expire(event_key, config.event_data_ttl)

    entry = {"event_id": event.event_id, "type": event.event_type.name}
    await redis_client.xadd(config.stream_key, entry, maxlen=config.max_stream_length, approximate=True)

    if event.task_id:
        task_stream = f"{config.task_stream_prefix}{event.task_id}"
        await redis_client.xadd(task_stream, entry, maxlen=config.max_task_stream_length, approximate=True)
        await redis_client.expire(task_stream, config.task_stream_ttl)
        await index_task_event(redis_client, config, event)

    await redis_client.publish(config.pubsub_channel, event_json)


async def delete_task_data(redis_client: Any, config: EventStreamConfig, task_id: str, event_ids: list[str]) -> None:
    """Delete the payload hash of every event, then the task stream and its index."""
    if event_ids:  # one DEL for all of them; DEL with no key is an error
        await redis_client.delete(*[f"{config.event_hash_prefix}{event_id}" for event_id in event_ids])
    await redis_client.delete(f"{config.task_stream_prefix}{task_id}")
    await drop_task_index(redis_client, config, task_id)
