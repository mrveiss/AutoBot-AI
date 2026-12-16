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
from events.types import EventType

#: Approximate MAXLEN of each per-task Redis stream, mirroring ``max_stream_length`` on the global one.
TASK_STREAM_MAX_LENGTH = env_int_clamped("AUTOBOT_EVENT_STREAM_TASK_MAX_LENGTH", 1000, 1, 1_000_000)
#: Seconds an event payload hash (and the deletion-index entry of its id) lives in Redis (7 days by default).
EVENT_DATA_TTL_SECONDS = env_int_clamped("AUTOBOT_EVENT_STREAM_DATA_TTL_SECONDS", 86400 * 7, 1, 31_536_000)
#: The per-task deletion index holds ids only (tens of bytes, not payloads), so it may outlast the task
#: stream's trim window by this multiple; beyond it the oldest ids fall back to the payload TTL.
TASK_INDEX_LENGTH_FACTOR = env_int_clamped("AUTOBOT_EVENT_STREAM_TASK_INDEX_LENGTH_FACTOR", 10, 1, 1000)
#: Events the in-memory manager keeps before evicting the oldest.
MEMORY_MAX_EVENTS = env_int_clamped("AUTOBOT_EVENT_STREAM_MEMORY_MAX_EVENTS", 10000, 1, 1_000_000)
#: Events buffered per in-memory subscriber; the oldest are dropped (counted) at the bound.
SUBSCRIBER_QUEUE_MAX = env_int_clamped("AUTOBOT_EVENT_STREAM_SUBSCRIBER_QUEUE_MAX", 1000, 1, 1_000_000)

#: Events a waiting consumer acts on (approval, human question/answer, steering): never droppable, admitted past
#: a subscriber's bound -- evicting one would silently lose a decision the agent loop is waiting for (#23256).
CONTROL_EVENT_TYPES = frozenset(
    {
        EventType.APPROVAL_REQUIRED,
        EventType.APPROVAL_RESPONSE,
        EventType.HUMAN_QUESTION,
        EventType.HUMAN_ANSWER,
        EventType.STEERING,
    }
)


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
    max_stream_length: int = 10000  # Maximum events in main stream
    max_task_stream_length: int = TASK_STREAM_MAX_LENGTH  # Approximate maximum events per task stream (#23256)
    task_stream_ttl: int = 86400  # 24 hours TTL for task streams
    event_data_ttl: int = EVENT_DATA_TTL_SECONDS  # TTL for event data (env-backed)

    # Performance
    batch_size: int = 100  # Events per batch for queries
