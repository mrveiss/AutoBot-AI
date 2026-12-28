# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Fan-out of in-memory event-stream events to subscriber queues (#23256).

Every ``EventType`` is content here (user input, agent responses, observations, control decisions), so an
event is never evicted from a subscriber's queue. ``publish`` is synchronous fan-out and must not wait on a
stalled subscriber, so each event is admitted with ``put_overbound``: past ``SUBSCRIBER_QUEUE_MAX`` it is
still queued, with a warning once per over-bound episode.

Growth has a hard ceiling, ``SUBSCRIBER_HARD_MAX``. A subscription whose queue reaches it is ENDED, never
silently thinned: it receives the terminal ``SUBSCRIBER_END`` sentinel (``subscribe`` stops its iterator
there, after the consumer has drained everything queued before it), is removed from the manager, and the
drop is counted under ``DROP_REASON_EVENT_SUBSCRIBER_ENDED``. The consumer sees end-of-stream, not a gap.
Consumers that read end-of-stream as a result (the agent loop's approval and human-answer waits) cannot yet
tell an ended subscription from a shut-down stream; that is #23371.
"""

from autobot_shared.bounded_queue import BoundedEventQueue
from autobot_shared.logging_manager import get_logger
from autobot_shared.monitoring.metrics.websocket import (
    DROP_NS_QUEUES,
    DROP_REASON_EVENT_SUBSCRIBER_ENDED,
    record_message_dropped,
)
from events.stream_config import SUBSCRIBER_HARD_MAX, SUBSCRIBER_QUEUE_MAX
from events.types import AgentEvent

logger = get_logger(__name__)

#: Terminal item of a subscriber queue: the subscription was ended by the manager.
SUBSCRIBER_END = object()


def new_subscriber_queue() -> BoundedEventQueue:
    """A subscriber queue bounded by ``SUBSCRIBER_QUEUE_MAX`` (over-bound admission, never eviction)."""
    return BoundedEventQueue(
        SUBSCRIBER_QUEUE_MAX,
        drop_namespace=DROP_NS_QUEUES,
        drop_reason=DROP_REASON_EVENT_SUBSCRIBER_ENDED,
        name="event stream subscriber queue",
    )


def _end_subscription(subscribers: list[BoundedEventQueue], queue: BoundedEventQueue) -> None:
    """End *queue*'s subscription: terminal sentinel, removal, one counted drop, one warning."""
    queue.put_overbound(SUBSCRIBER_END)
    discard_subscriber(subscribers, queue)
    record_message_dropped(DROP_NS_QUEUES, DROP_REASON_EVENT_SUBSCRIBER_ENDED)
    logger.warning("Ending an event stream subscription: its queue reached the hard ceiling (%d)", queue.qsize() - 1)


def fan_out_event(subscribers: list[BoundedEventQueue], event: AgentEvent) -> None:
    """Admit *event* to every subscriber without blocking; end any subscription at the hard ceiling."""
    # The ceiling never sits below the bound: a raised SUBSCRIBER_QUEUE_MAX must not end queues early.
    ceiling = max(SUBSCRIBER_HARD_MAX, SUBSCRIBER_QUEUE_MAX)
    for queue in list(subscribers):
        if queue.qsize() >= ceiling:
            _end_subscription(subscribers, queue)
        else:
            queue.put_overbound(event)


def discard_subscriber(subscribers: list[BoundedEventQueue], queue: BoundedEventQueue) -> None:
    """Remove *queue* if still registered (an ended subscription was already removed)."""
    if queue in subscribers:
        subscribers.remove(queue)
