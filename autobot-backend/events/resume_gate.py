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

Where more is held back than can be handed over at once, the client is sent a ``resync`` instead.
"""

from events.client_sender import CLIENT_QUEUE_MAX

_NOTHING_SEEN: tuple[int, frozenset] = (0, frozenset())
#: Held messages are queued in one go, and the client's queue may hold other channels' already.
HELD_MAX = max(1, CLIENT_QUEUE_MAX // 2)


class ResumeGate:
    """Per client and channel: what is held back, and what the client already has."""

    def __init__(self) -> None:
        self._held: dict[tuple[int, str], list[tuple[dict, bool]]] = {}
        self._seen: dict[tuple[int, str], tuple[int, frozenset]] = {}
        self._overflowed: set[tuple[int, str]] = set()  # held slots that will be answered with resync

    def hold(self, client: int, channel: str) -> None:
        """Hold back the live events of *channel* for *client* until :meth:`release`."""
        self._held[(client, channel)] = []
        self._overflowed.discard((client, channel))

    def admit(self, client: int, message: dict, numbered: bool) -> bool:
        """Whether *message* goes to *client* now. *numbered*: its id is the shared Redis sequence."""
        slot = (client, message.get("channel"))
        held = self._held.get(slot)
        if held is not None:
            if len(held) < HELD_MAX and slot not in self._overflowed:
                held.append((message, numbered))
            else:
                self._overflowed.add(slot)
                held.clear()
            return False
        return not self._has(slot, message, numbered)

    def release(self, client: int, channel: str, floor: int, replayed: list[dict]) -> list[dict]:
        """End the hold. Returns the held messages the client does not have yet, or one ``resync``.

        *floor* is the number the client said it had; *replayed* is what was just sent to it.
        """
        slot = (client, channel)
        self._seen[slot] = (floor, frozenset(message.get("event_id") for message in replayed))
        held = self._held.pop(slot, [])
        if slot in self._overflowed:
            self._overflowed.discard(slot)
            return [{"type": "resync", "channel": channel, "reason": "resume_overflow"}]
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
        self._overflowed -= {s for s in self._overflowed if s[0] == client and channel in (None, s[1])}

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
