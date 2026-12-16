# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Bounded chunk queue for streamed command execution (#23256).

Command output is content: it is never dropped. At the bound the producer
(the process-output reader) BLOCKS, which backpressures the subprocess pipe;
only the end-of-stream sentinel is admitted past the bound.
"""

from autobot_shared.bounded_queue import BoundedEventQueue
from autobot_shared.env_utils import env_int_clamped

#: Output chunks buffered between a streamed command and its consumer.
CHUNK_QUEUE_MAX = env_int_clamped("AUTOBOT_EXEC_STREAM_CHUNK_QUEUE_MAX", 1000, 1, 1_000_000)


def new_chunk_queue() -> BoundedEventQueue:
    """A chunk queue whose producer blocks when full (content is never dropped)."""
    return BoundedEventQueue(CHUNK_QUEUE_MAX, name="exec chunk queue")
