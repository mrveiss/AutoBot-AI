# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How much the live audio channel takes: messages, audio, sessions and recognitions (#22986).

A user's sessions are counted across worker processes with one lease per slot (``LeaderLease``), renewed while the
session lasts and released when it ends; a worker that dies frees its slots when their time runs out.

A recognition runs on a thread that cannot be stopped, so its place is held until it ends, whether or not anybody
still waits for it.
"""

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Optional

from autobot_shared.env_registry import env
from autobot_shared.leader_lease import LeaderLease
from autobot_shared.logging_manager import get_logger
from autobot_shared.store_authority import system_of_record
from services.voice_audio_protocol import BUSY, TOO_MANY, UNAVAILABLE, ChannelEnding

logger = get_logger(__name__)

MAX_FRAME_BYTES = env("AUTOBOT_VOICE_INGEST_MAX_FRAME_BYTES")
RATE_FACTOR = env("AUTOBOT_VOICE_INGEST_RATE_FACTOR")
BURST_SECONDS = env("AUTOBOT_VOICE_INGEST_BURST_SECONDS")
PENDING_UTTERANCES = env("AUTOBOT_VOICE_INGEST_PENDING_UTTERANCES")
MAX_SESSION_SECONDS = env("AUTOBOT_VOICE_INGEST_MAX_SESSION_SECONDS")
IDLE_SECONDS = env("AUTOBOT_VOICE_INGEST_IDLE_SECONDS")
SESSIONS_PER_USER = env("AUTOBOT_VOICE_INGEST_SESSIONS_PER_USER")
SESSIONS_PER_WORKER = env("AUTOBOT_VOICE_INGEST_SESSIONS_PER_WORKER")
HEARTBEAT_SECONDS = env("AUTOBOT_VOICE_INGEST_HEARTBEAT_SECONDS")
SLOT_TTL_SECONDS = env("AUTOBOT_VOICE_INGEST_SLOT_TTL_SECONDS")
MESSAGES_PER_SECOND = env("AUTOBOT_VOICE_INGEST_MESSAGES_PER_SECOND")
RECOGNITIONS_PER_WORKER = env("AUTOBOT_VOICE_INGEST_RECOGNITIONS_PER_WORKER")

_SYSTEM_OF_RECORD = system_of_record("voice_audio_session_slot")
_open_sessions = 0  # of this worker process


_recognitions: "dict[asyncio.Future, bool]" = {}  # in flight in this worker process; True: a partial


class Allowance:
    """So much per second, after a burst of *burst*; not more. Used for seconds of audio and for messages."""

    def __init__(self, per_second: float, burst: float) -> None:
        self._per_second = per_second
        self._burst = self._allowed = float(burst)
        self._at = time.monotonic()

    def admits(self, amount: float) -> bool:
        """Whether *amount* may be taken now; taken if so."""
        now = time.monotonic()
        self._allowed = min(self._burst, self._allowed + (now - self._at) * self._per_second)
        self._at = now
        if amount > self._allowed:
            return False
        self._allowed -= amount
        return True


class RecognitionsFull(RuntimeError):
    """This worker process has as many live recognitions running as it takes."""


def _recognition_ended(work: asyncio.Future) -> None:
    _recognitions.pop(work, None)
    if not work.cancelled():
        work.exception()  # retrieved: nobody may be waiting for it any more


def partial_in_flight() -> bool:
    return any(_recognitions.values())


async def run_recognition(start: Callable[[], Awaitable[Any]], *, stops_with_caller: bool, guess: bool = False) -> Any:
    """``start()`` in one of the process's places, held until the work has ended. A *guess* never takes the last one.

    A caller that is cancelled leaves the work to end by itself, unless *stops_with_caller*: a request to a provider
    can be stopped, an inference thread cannot. Raises :class:`RecognitionsFull`.
    """
    if len(_recognitions) >= RECOGNITIONS_PER_WORKER - int(guess):
        raise RecognitionsFull()
    work = asyncio.ensure_future(start())  # the task takes the caller's context with it
    _recognitions[work] = guess
    work.add_done_callback(_recognition_ended)
    try:
        await asyncio.wait([work])  # which, cancelled, leaves the work running
    except asyncio.CancelledError:
        if stops_with_caller:
            work.cancel()
        raise
    return work.result()


def renewal_seconds() -> float:
    """How often a session renews its slot: the heartbeat, and never less often than three times in its lifetime."""
    return min(HEARTBEAT_SECONDS, SLOT_TTL_SECONDS / 3)


class SessionSlot:
    """One session's place: among its worker's sessions, and among its user's."""

    def __init__(self, user_id: str) -> None:
        self._user_id = user_id
        self._lease: Optional[LeaderLease] = None
        self._counted = False
        self._renewed_at = 0.0

    async def take(self) -> Optional[ChannelEnding]:
        """Take a place; the ending to give when there is none."""
        global _open_sessions  # noqa: PLW0603
        if _open_sessions >= SESSIONS_PER_WORKER:
            return BUSY
        _open_sessions += 1
        self._counted = True
        for number in range(SESSIONS_PER_USER):
            lease = self._slot_lease(number)
            state = await self._hold(lease)
            if state is None:
                return UNAVAILABLE  # nothing says how many this user has
            if state:
                self._lease, self._renewed_at = lease, time.monotonic()
                return None
        return TOO_MANY

    def _slot_lease(self, number: int) -> LeaderLease:
        return LeaderLease(
            key=f"voice:stream:slot:{self._user_id}:{number}",
            ttl_ms=SLOT_TTL_SECONDS * 1000,
            worker_id=uuid.uuid4().hex,
            label="live voice session slot",
        )

    async def _hold(self, lease: LeaderLease) -> Optional[bool]:
        """True held, False another's, None when Redis gave no answer in time."""
        try:
            return await asyncio.wait_for(lease.hold_or_refresh(), renewal_seconds())
        except Exception as exc:  # noqa: BLE001 - no answer, whatever the reason
            logger.warning("A live voice session slot could not be asked for: %s", type(exc).__name__)
            return None

    async def beat(self) -> Optional[ChannelEnding]:
        """Renew; the ending to give once the place may be somebody else's."""
        asked_at = time.monotonic()
        state = await self._hold(self._lease)
        if state:
            self._renewed_at = asked_at
        elif state is False:
            return TOO_MANY
        elif time.monotonic() - self._renewed_at + renewal_seconds() >= SLOT_TTL_SECONDS:
            return UNAVAILABLE
        return None

    async def release(self) -> None:
        global _open_sessions  # noqa: PLW0603
        if self._counted:
            self._counted = False
            _open_sessions -= 1
        if self._lease is not None:
            lease, self._lease = self._lease, None
            await lease.release()
