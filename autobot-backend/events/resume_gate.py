# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Keep a resuming client from getting an event twice, or live events ahead of its replay (#24508).

While the replay of a channel is sent to a client, the channel's live events for it are held back.
Afterwards they are handed over without those the replay already carried. A relayed event can also
arrive here after the replay ended, so the skip stays until the client subscribes the channel afresh,
leaves it, or is told to resync. A number far below what the client had ends it too: no late copy is
that old, so the sequence started again.
"""

from events.client_sender import CLIENT_QUEUE_MAX

_NOTHING_SEEN: tuple[int, frozenset] = (0, frozenset())


class ResumeGate:
    """Per client and channel: what is held back, and what the client already has."""

    def __init__(self) -> None:
        self._held: dict[tuple[int, str], list[tuple[dict, bool]]] = {}
        self._seen: dict[tuple[int, str], tuple[int, frozenset]] = {}

    def hold(self, client: int, channel: str) -> None:
        """Hold back the live events of *channel* for *client* until :meth:`release`."""
        self._held[(client, channel)] = []

    def admit(self, client: int, message: dict, numbered: bool) -> bool:
        """Whether *message* goes to *client* now. *numbered*: its id is the shared Redis sequence."""
        slot = (client, message.get("channel"))
        held = self._held.get(slot)
        if held is not None:
            if len(held) <= CLIENT_QUEUE_MAX:  # one past the queue's size: handing it over drops the client
                held.append((message, numbered))
            return False
        return not self._has(slot, message, numbered)

    def release(self, client: int, channel: str, floor: int, replayed: list[dict]) -> list[dict]:
        """End the hold. Returns the held messages the client does not have yet.

        *floor* is the number the client said it had; *replayed* is what was just sent to it.
        """
        slot = (client, channel)
        self._seen[slot] = (floor, frozenset(message.get("event_id") for message in replayed))
        held = self._held.pop(slot, [])
        return [message for message, numbered in held if not self._has(slot, message, numbered)]

    def forget_seen(self, client: int | None = None, channel: str | None = None) -> None:
        """Stop skipping for *client* (or everyone) on *channel* (or every channel). Holds stay."""
        for slot in [s for s in self._seen if client in (None, s[0]) and channel in (None, s[1])]:
            del self._seen[slot]

    def forget(self, client: int, channel: str | None = None) -> None:
        """Drop the state of *client* for *channel*, or for every channel."""
        for store in (self._held, self._seen):
            for slot in [s for s in store if s[0] == client and channel in (None, s[1])]:
                del store[slot]

    def _has(self, slot: tuple[int, str], message: dict, numbered: bool) -> bool:
        floor, replayed = self._seen.get(slot, _NOTHING_SEEN)
        event_id = message.get("event_id")
        if not numbered or event_id is None:
            return False
        if event_id in replayed:
            return True
        if event_id > floor:
            return False
        if floor - event_id < CLIENT_QUEUE_MAX:
            return True
        del self._seen[slot]
        return False
