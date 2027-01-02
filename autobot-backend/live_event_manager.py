# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Live Event Manager - Scoped Real-Time Events (#1408)

In-memory channel router for WebSocket-based entity-scoped event streaming.
Subscribers are this process's own; events reach the other processes' subscribers through
``events/live_relay.py`` (#24508).
Supports channels: agent:{id}, task:{id}, workflow:{id}, heartbeat:{id}, canvas:{id}, mcp:resource:{hash},
knowledge:changes, global
"""

import asyncio
from functools import partial
from typing import Awaitable, Callable, Dict, Set

from fastapi import WebSocket
from starlette.websockets import WebSocketState

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.logging_manager import get_logger
from autobot_shared.monitoring.metrics.websocket import (
    DROP_NS_LIVE_EVENTS,
    DROP_REASON_CLIENT_NOT_CONNECTED,
    DROP_REASON_CLIENT_SEND_FAILED,
    record_message_dropped,
)
from autobot_shared.singleton_factory import lazy_singleton
from events.channel_stream import get_channel_event_stream
from events.client_sender import CLIENT_SEND_TIMEOUT_S, WS_CLOSE_TRY_AGAIN_LATER, ClientSender
from events.live_relay import LiveEventRelay
from events.resume_gate import ResumeGate

#: Event types a `global` subscriber receives even when they are published on a
#: scoped channel (#17363).
#:
#: `global` admits every authenticated client (`api/live_events.py:_authorize_channel`),
#: and this manager used to mirror EVERY non-`global` publish to those subscribers.
#: So `agent:{user_id}` scoping was correct at the publish site and void at the
#: delivery boundary: an operator's goal text, shell command and stdout reached
#: every signed-in client regardless of the channel they were addressed to.
#:
#: The mirror is not removed, because #15949 depends on it -- the claim-projection
#: dashboard subscribes to `global` and reads claim events published on
#: `agent:{agent_id}`, and that issue rejected a second publish to `global` as
#: double-delivery with mismatched event ids.
#:
#: It is keyed on the EVENT TYPE rather than the channel prefix because `agent:`
#: is overloaded: `agent:{user_id}` is a human operator's private channel and
#: `agent:{agent_id}` is an automation agent's claim channel. A prefix rule cannot
#: separate them; these three names can.
#:
#: An ALLOWLIST on purpose. A denylist of known-sensitive event types cannot see a
#: new one, so a scoped channel would be public by default -- which is the defect
#: this replaces.
MIRRORED_TO_GLOBAL_SUBSCRIBERS = frozenset(
    {
        "work_claim_acquired",  # services/claim_projection.py ACQUIRED  (#15949)
        "work_claim_released",  # services/claim_projection.py RELEASED  (#15949)
        "work_claim_conflict",  # services/claim_projection.py CONFLICT  (#15949)
    }
)

logger = get_logger(__name__)

# #14819: session and chat make a conversation addressable, which is what lets
# several clients subscribe to the same conversation instead of falling back to
# ``global``.
_VALID_PREFIXES = {
    "agent",
    "task",
    "workflow",
    "heartbeat",
    "company",
    "board",
    "session",
    "chat",
    # #17020: canvas cell updates. A channel rather than a WebSocket route, per
    # EVENT_STATE_DOCTRINE principle 5 -- `useCanvasWebSocket` opened a bespoke
    # `/api/canvas/{id}/ws` that the backend never served, and serving it would
    # have made a third parallel delivery system of the kind principle 1 names.
    "canvas",
    # #23560: knowledge-change events, filtered per subscriber (`_cut_for_reader`).
    "knowledge",
    # #24551: ``mcp:resource:{hash}``, a followed MCP resource (services/mcp_resource_channels.py).
    "mcp",
}


def _is_valid_channel(channel: str) -> bool:
    """Return True for a valid channel — a known ``{prefix}:{id}`` form, or ``global``."""
    if channel == "global":
        return True
    parts = channel.split(":", 1)
    return len(parts) == 2 and parts[0] in _VALID_PREFIXES and bool(parts[1])


async def _cut_for_reader(ws: WebSocket, message: dict) -> dict | None:
    """One queued message as this socket's user gets it: a knowledge change is cut to what they may read (#23560)."""
    # Only events carry knowledge; a control frame (`resync`) has nothing to cut and must arrive.
    if message.get("type") == "live_event" and message.get("channel", "").startswith("knowledge:"):
        from knowledge.change_events import for_subscriber  # lazy: the knowledge layer imports this module

        return await for_subscriber(ws, message)
    return message


async def _send_json(ws: WebSocket, message: dict) -> None:
    await ws.send_json(message)


class LiveEventManager:
    """In-memory channel router for scoped WebSocket events."""

    def __init__(self) -> None:
        self._subscriptions: Dict[str, Set[WebSocket]] = {}
        self._client_channels: Dict[int, Set[str]] = {}
        # #23255: one bounded queue + writer task per connected client.
        self._senders: Dict[int, ClientSender] = {}
        self._dropping: Set[int] = set()  # clients with a drop in flight: ws.close() runs once (#23255)
        self._lock = asyncio.Lock()
        self._resume = ResumeGate()
        self._closers: Dict[str, Callable[[], Awaitable[None]]] = {}  # run by shutdown
        #: Listens only after ``relay.start()``, which the application's lifespan calls (#24508).
        self.relay = LiveEventRelay(self._deliver_relayed, self._announce_gap)
        self.relay.mirrored = MIRRORED_TO_GLOBAL_SUBSCRIBERS

    def _ws_key(self, ws: WebSocket) -> int:
        return id(ws)

    async def subscribe(self, ws: WebSocket, channel: str) -> bool:
        """Subscribe a WebSocket to a channel. Returns False if channel is invalid."""
        if not _is_valid_channel(channel):
            logger.warning("Rejected invalid channel subscription: %s", channel)
            return False
        if getattr(ws, "client_state", None) == WebSocketState.DISCONNECTED:
            logger.debug("Ignoring subscribe from a closed socket")
            return False
        async with self._lock:
            if channel not in self._subscriptions:
                self._subscriptions[channel] = set()
            self._subscriptions[channel].add(ws)
            key = self._ws_key(ws)
            self._ensure_sender(ws)
            if key not in self._client_channels:
                self._client_channels[key] = set()
            self._client_channels[key].add(channel)
            self._resume.forget_seen(key, channel)  # a resume sets it anew when it releases (#24508)
        logger.debug("Client subscribed to channel: %s", channel)
        return True

    def followed_channels(self, prefix: str) -> list[str]:
        """The channels starting with *prefix* that a client of this process follows."""
        return [name for name in self._subscriptions if name.startswith(prefix)]

    async def unsubscribe(self, ws: WebSocket, channel: str) -> None:
        """Remove a WebSocket from a channel."""
        async with self._lock:
            if channel in self._subscriptions:
                self._subscriptions[channel].discard(ws)
                if not self._subscriptions[channel]:
                    del self._subscriptions[channel]
            key = self._ws_key(ws)
            if key in self._client_channels:
                self._client_channels[key].discard(channel)
            self._resume.forget(key, channel)
        logger.debug("Client unsubscribed from channel: %s", channel)

    def _ensure_sender(self, ws: WebSocket) -> None:
        """Create the client's sender on first subscribe (caller holds the lock)."""
        key = self._ws_key(ws)
        if key not in self._senders:

            async def on_drop(_sender: ClientSender, _reason: str) -> None:
                await self._drop_client(ws)

            self._senders[key] = ClientSender(
                partial(_send_json, ws),
                prepare=partial(_cut_for_reader, ws),
                namespace=DROP_NS_LIVE_EVENTS,
                failure_reason=DROP_REASON_CLIENT_SEND_FAILED,
                on_drop=on_drop,
            )

    async def remove_client(self, ws: WebSocket) -> None:
        """Remove a disconnected client from all subscriptions and stop its writer."""
        async with self._lock:
            key = self._ws_key(ws)
            channels = self._client_channels.pop(key, set())
            sender = self._senders.pop(key, None)
            self._resume.forget(key)
            for channel in channels:
                if channel in self._subscriptions:
                    self._subscriptions[channel].discard(ws)
                    if not self._subscriptions[channel]:
                        del self._subscriptions[channel]
        if sender is not None:
            await sender.aclose()
        logger.debug("Client removed from all channel subscriptions")

    async def _drop_client(self, ws: WebSocket) -> None:
        """Remove a stalled client, then close its socket within the send timeout (#23255).

        Idempotent: a client already removed, or with a drop in flight, is left alone, so a burst of
        publishes that each see the overflow closes the socket once.
        """
        key = self._ws_key(ws)
        if key not in self._senders or key in self._dropping:
            return
        self._dropping.add(key)
        try:
            await self.remove_client(ws)
            await asyncio.wait_for(ws.close(code=WS_CLOSE_TRY_AGAIN_LATER), CLIENT_SEND_TIMEOUT_S)
        except Exception as exc:
            logger.debug("Closing dropped live-event client failed: %s", exc)
        finally:
            self._dropping.discard(key)

    async def drain(self) -> None:
        """Wait until every client's queued messages have been handed to its socket (bounded per client)."""
        await asyncio.gather(*(sender.drain() for sender in list(self._senders.values())))

    def at_shutdown(self, name: str, close: Callable[[], Awaitable[None]]) -> None:
        """Have :meth:`shutdown` end work that publishes here, before delivery stops."""
        self._closers[name] = close

    async def shutdown(self) -> None:
        """Deliver what is queued, then stop every writer task (app shutdown).

        Delivery is asynchronous, so messages published just before shutdown may still be queued: they
        are drained first, each client bounded by the send timeout. What a stalled client had not
        received by then is lost with its connection.
        """
        await self.relay.stop()  # first: what the closers publish is then delivered here directly
        for name, close in list(self._closers.items()):
            try:
                await close()
            except Exception as exc:
                logger.warning("Shutting down %s failed: %s", name, type(exc).__name__)
        await self.relay.stop()  # again: ends the resync a failed publish above may owe
        await self.drain()
        async with self._lock:
            senders = list(self._senders.values())
            self._senders.clear()
            self._subscriptions.clear()
            self._client_channels.clear()
        for sender in senders:
            await sender.aclose()

    async def _build_message(self, channel: str, event_type: str, payload: dict, durable: bool) -> dict:
        """Allocate the event id, build the wire message, and record it if durable (#14817, #14818)."""
        event_id = await get_channel_event_stream().next_event_id(channel)
        message = {
            "type": "live_event",
            "channel": channel,
            "event_type": event_type,
            "event_id": event_id,
            "payload": payload,
        }
        if durable:
            await get_channel_event_stream().append(channel, message)
        return message

    def _recipients_for(self, channel: str, event_type: str) -> Set[WebSocket]:
        """Snapshot of subscribers for the channel, plus `global` where mirrored (caller holds the lock)."""
        recipients: Set[WebSocket] = set(self._subscriptions.get(channel, set()))
        if channel != "global" and event_type in MIRRORED_TO_GLOBAL_SUBSCRIBERS:
            recipients.update(self._subscriptions.get("global", set()))
        return recipients

    def hold(self, ws: WebSocket, channel: str) -> None:
        """Hold back *channel*'s live events for *ws* while its replay is sent; end with :meth:`release`."""
        self._resume.hold(self._ws_key(ws), channel)

    def release(self, ws: WebSocket, channel: str, floor: int, replayed: list) -> None:
        """Queue what was held back and the replay did not carry."""
        key = self._ws_key(ws)
        held = self._resume.release(key, channel, floor, replayed)
        sender = self._senders.get(key)
        for message in held if sender is not None else []:
            if not sender.enqueue(message):
                fire_and_forget(self._drop_client(ws), name="live-event-drop-client")
                return

    async def _deliver_relayed(self, message: dict) -> None:
        """Queue an event the relay received for this process's subscribers of its channel."""
        channel = message.get("channel", "")
        if not _is_valid_channel(channel):
            return
        async with self._lock:
            recipients = self._recipients_for(channel, message.get("event_type", ""))
        _sent, disconnected = await self._send_to_clients(recipients, message, numbered=True)
        for ws in disconnected:  # not awaited: closing one client must not hold up the listener
            fire_and_forget(self.remove_client(ws), name="live-event-remove-client")

    async def _announce_gap(self, channel: str | None = None) -> None:
        """Tell the subscribers of *channel*, or of every channel, that events may be missing from it."""
        async with self._lock:
            subscribed = [(name, set(ws)) for name, ws in self._subscriptions.items() if channel in (None, name)]
        self._resume.forget_seen(channel=channel)  # the sequence may have started again
        for name, clients in subscribed:
            await self._send_to_clients(clients, {"type": "resync", "channel": name, "reason": "relay_interrupted"})

    async def _send_to_clients(self, clients: Set[WebSocket], message: dict, numbered: bool = False) -> tuple:
        """Queue the message per client without awaiting any network send (#23255).

        Returns ``(queued_count, not-connected clients to remove)``. A client whose
        queue is full is dropped in the background; a client already removed (no
        sender) is skipped.
        """
        disconnected: list = []
        sent = 0
        for ws in clients:
            sender = self._senders.get(self._ws_key(ws))
            if sender is None:
                continue
            if ws.client_state != WebSocketState.CONNECTED:
                record_message_dropped(DROP_NS_LIVE_EVENTS, DROP_REASON_CLIENT_NOT_CONNECTED)
                disconnected.append(ws)
            elif not self._resume.admit(self._ws_key(ws), message, numbered):
                continue
            elif sender.enqueue(message):
                sent += 1
            else:
                fire_and_forget(self._drop_client(ws), name="live-event-drop-client")
        return sent, disconnected

    async def publish(self, channel: str, event_type: str, payload: dict, *, durable: bool = False) -> int:
        """Publish to the channel's subscribers in every process, and to `global` only where allowed.

        #14817: the sequence number comes from Redis ``INCR``, so it is monotonic across restarts and
        shared between workers. It previously came from a process-local dict, which reset on restart
        and diverged across processes — an id a client trusts but which silently restarts is worse
        than no id at all.

        Delivery is asynchronous: each client has its own bounded queue and writer. The returned count
        is of this process's clients the message was queued for, or, when the relay's listener delivers
        it (#24508), will be queued for. A client whose queue overflows or whose send times out is
        dropped and closed.

        ``durable`` additionally records the event in the channel's replay
        window so a reconnecting client can ask for what it missed (#14818).
        """
        if not _is_valid_channel(channel):
            logger.warning("Publish to invalid channel ignored: %s", channel)
            return 0
        # A replay is sent as it was recorded, so what is cut for each reader is never recorded (#23560).
        durable = durable and not channel.startswith("knowledge:")
        draft = {"type": "live_event", "channel": channel, "event_type": event_type, "payload": payload}
        relayed = await self.relay.publish_event(channel, draft, durable)
        if relayed is None:  # Redis wrote nothing: this process's clients only, as without a relay
            message, direct = await self._build_message(channel, event_type, payload, durable), True
        else:
            message, direct = relayed
        if message is None:
            return 0  # no answer from Redis, and the listener has already delivered it here
        async with self._lock:
            recipients_copy = self._recipients_for(channel, event_type)
        if not direct:
            return len(recipients_copy)  # the listener delivers it, in number order with the others'
        sent, disconnected = await self._send_to_clients(recipients_copy, message, numbered=relayed is not None)
        for ws in disconnected:
            await self.remove_client(ws)
        logger.debug("Published %s -> %s (event_id=%s, sent=%d)", event_type, channel, message.get("event_id"), sent)
        return sent


get_live_event_manager = lazy_singleton(LiveEventManager)


async def publish_live_event(channel: str, event_type: str, payload: dict) -> int:
    """Convenience helper to publish a scoped live event.

    Example:
        await publish_live_event("task:abc123", "task_progress", {"pct": 50})
        await publish_live_event("global", "cost_warning", {"threshold": 10.0})
    """
    return await get_live_event_manager().publish(channel, event_type, payload)
