# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Event stream configuration and its env-backed bounds (#23256).

Split out of ``stream_manager`` (at its file-size ceiling) so the bounds live
beside the config they extend.
"""

from dataclasses import dataclass

from autobot_shared.env_utils import env_int_clamped

#: Approximate MAXLEN of the main Redis stream, which holds the events of all tasks.
MAIN_STREAM_MAX_LENGTH = env_int_clamped("AUTOBOT_EVENT_STREAM_MAX_LENGTH", 10000, 1, 10_000_000)
#: Seconds a per-task stream lives after its last event (24 hours by default). An event is readable only while its
#: payload lives as well, so a longer value than EVENT_DATA_TTL_SECONDS adds nothing.
TASK_STREAM_TTL_SECONDS = env_int_clamped("AUTOBOT_EVENT_STREAM_TASK_TTL_SECONDS", 86400, 1, 31_536_000)
#: Approximate MAXLEN of each per-task Redis stream, mirroring ``max_stream_length`` on the global one.
TASK_STREAM_MAX_LENGTH = env_int_clamped("AUTOBOT_EVENT_STREAM_TASK_MAX_LENGTH", 1000, 1, 1_000_000)
#: Seconds an event payload hash (and the deletion-index entry of its id) lives in Redis (7 days by default).
EVENT_DATA_TTL_SECONDS = env_int_clamped("AUTOBOT_EVENT_STREAM_DATA_TTL_SECONDS", 86400 * 7, 1, 31_536_000)
#: The per-task deletion index holds ids only (tens of bytes, not payloads), so it may outlast the task
#: stream's trim window by this multiple; beyond it the oldest ids fall back to the payload TTL.
TASK_INDEX_LENGTH_FACTOR = env_int_clamped("AUTOBOT_EVENT_STREAM_TASK_INDEX_LENGTH_FACTOR", 10, 1, 1000)
#: Events the in-memory manager keeps before evicting the oldest.
MEMORY_MAX_EVENTS = env_int_clamped("AUTOBOT_EVENT_STREAM_MEMORY_MAX_EVENTS", 10000, 1, 1_000_000)
#: Events an in-memory subscriber buffers before over-bound admission (with a warning) begins.
SUBSCRIBER_QUEUE_MAX = env_int_clamped("AUTOBOT_EVENT_STREAM_SUBSCRIBER_QUEUE_MAX", 1000, 1, 1_000_000)
#: Hard ceiling of an in-memory subscriber's queue (8x the bound by default): a subscription that reaches it is
#: ENDED (terminal sentinel, counted), never silently thinned.
SUBSCRIBER_HARD_MAX = env_int_clamped("AUTOBOT_EVENT_STREAM_SUBSCRIBER_HARD_MAX", 8000, 1, 8_000_000)


@dataclass
class EventStreamConfig:
    """Event stream configuration"""

    # Redis key patterns
    stream_key: str = "autobot:events:stream"
    task_stream_prefix: str = "autobot:events:task:"
    task_index_prefix: str = "autobot:events:task_ids:"  # deletion index, independent of the trimmed task stream
    pubsub_channel: str = "autobot:events:live"
    event_hash_prefix: str = "autobot:events:data:"

    # Retention settings
    max_stream_length: int = MAIN_STREAM_MAX_LENGTH  # Approximate maximum events in the main stream
    max_task_stream_length: int = TASK_STREAM_MAX_LENGTH  # Approximate maximum events per task stream (#23256)
    task_stream_ttl: int = TASK_STREAM_TTL_SECONDS  # TTL for task streams
    event_data_ttl: int = EVENT_DATA_TTL_SECONDS  # TTL for event data (env-backed)

    # Performance
    batch_size: int = 100  # Events per batch for queries
