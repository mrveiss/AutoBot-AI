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

#: Approximate MAXLEN of each per-task Redis stream, mirroring ``max_stream_length`` on the global one.
TASK_STREAM_MAX_LENGTH = env_int_clamped("AUTOBOT_EVENT_STREAM_TASK_MAX_LENGTH", 1000, 1, 1_000_000)
#: Events the in-memory manager keeps before evicting the oldest.
MEMORY_MAX_EVENTS = env_int_clamped("AUTOBOT_EVENT_STREAM_MEMORY_MAX_EVENTS", 10000, 1, 1_000_000)
#: Events buffered per in-memory subscriber; the oldest are dropped (counted) at the bound.
SUBSCRIBER_QUEUE_MAX = env_int_clamped("AUTOBOT_EVENT_STREAM_SUBSCRIBER_QUEUE_MAX", 1000, 1, 1_000_000)


@dataclass
class EventStreamConfig:
    """Event stream configuration"""

    # Redis key patterns
    stream_key: str = "autobot:events:stream"
    task_stream_prefix: str = "autobot:events:task:"
    pubsub_channel: str = "autobot:events:live"
    event_hash_prefix: str = "autobot:events:data:"

    # Retention settings
    max_stream_length: int = 10000  # Maximum events in main stream
    max_task_stream_length: int = TASK_STREAM_MAX_LENGTH  # Approximate maximum events per task stream (#23256)
    task_stream_ttl: int = 86400  # 24 hours TTL for task streams
    event_data_ttl: int = 86400 * 7  # 7 days TTL for event data

    # Performance
    batch_size: int = 100  # Events per batch for queries
