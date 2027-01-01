# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How much the live audio channel takes: frame sizes, the rate of audio, and how many sessions (#22986).

A user's sessions are counted across worker processes with one lease per slot (``LeaderLease``), renewed while the
session lasts and released when it ends; a worker that dies frees its slots when their time runs out.
"""

import asyncio
import time
import uuid
from typing import Optional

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

_SYSTEM_OF_RECORD = system_of_record("voice_audio_session_slot")
_open_sessions = 0  # of this worker process


class AudioRate:
    """Audio may arrive a little faster than it is spoken, after a burst; not more."""

    def __init__(self) -> None:
        self._allowed = float(BURST_SECONDS)
        self._at = time.monotonic()

    def admits(self, seconds: float) -> bool:
        """Whether *seconds* of audio may be taken now; taken if so."""
        now = time.monotonic()
        self._allowed = min(float(BURST_SECONDS), self._allowed + (now - self._at) * RATE_FACTOR)
        self._at = now
        if seconds > self._allowed:
            return False
        self._allowed -= seconds
        return True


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
            return await asyncio.wait_for(lease.hold_or_refresh(), HEARTBEAT_SECONDS)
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
        elif time.monotonic() - self._renewed_at + HEARTBEAT_SECONDS >= SLOT_TTL_SECONDS:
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
