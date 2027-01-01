# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Guesses at the sentence still being spoken, on the live audio channel (#22986).

The recognisers take whole clips, so a partial is a fresh recognition of the utterance so far: it replaces the one
before, may differ from it completely, and is only shown. Only this server's recogniser makes them. Finals come
first: no partial starts while any session of this worker process has a final waiting, one partial runs at a time
in the process, and one that ends after its utterance has is dropped.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Optional

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from services import voice_audio_limits as limits
from services.voice_audio_protocol import AudioChannel
from voice_processing.hallucination_filter import transcript_text_withheld

logger = get_logger(__name__)

#: Seconds of new speech between two partials of one utterance; 0 sends none.
PARTIAL_INTERVAL_SECONDS = env("AUTOBOT_VOICE_INGEST_PARTIAL_INTERVAL_MS") / 1000

_open_guessers: "set[PartialGuesses]" = set()  # of this worker process
_guessing = False


def _guessed(_task: asyncio.Task) -> None:
    global _guessing  # noqa: PLW0603
    _guessing = False


class PartialGuesses:
    """One session's partials.

    *guess* recognises PCM on this server and answers None where it cannot (no model loaded, or an external
    provider chosen by now).
    """

    def __init__(
        self, channel: AudioChannel, segmenter, guess: Callable[[bytes], Awaitable[Optional[dict]]], local: bool
    ) -> None:
        self.enabled = local and PARTIAL_INTERVAL_SECONDS > 0
        self.finals_waiting = 0
        self._channel = channel
        self._segmenter = segmenter
        self._guess = guess
        self._utterance: Optional[int] = None
        self._revision = 0
        self._next_at = 0.0
        self._task: Optional[asyncio.Task] = None
        _open_guessers.add(self)

    def consider(self) -> None:
        """Start a partial of the utterance being spoken, when one is due and nothing is ahead of it."""
        global _guessing  # noqa: PLW0603
        utterance = self._segmenter.utterance
        if not self.enabled or utterance is None:
            return
        if utterance != self._utterance:
            self._utterance, self._revision, self._next_at = utterance, 0, PARTIAL_INTERVAL_SECONDS
        # ``partial_in_flight``: one whose session has gone still holds the engine.
        busy = _guessing or limits.partial_in_flight() or any(other.finals_waiting for other in _open_guessers)
        if busy or self._segmenter.seconds < self._next_at:
            return
        _guessing = True
        self._next_at = self._segmenter.seconds + PARTIAL_INTERVAL_SECONDS
        self._task = asyncio.create_task(self._send_guess(utterance, self._segmenter.audio()))
        self._task.add_done_callback(_guessed)

    async def _send_guess(self, utterance: int, audio: bytes) -> None:
        try:
            with transcript_text_withheld():
                result = await self._guess(audio)
        except Exception as exc:  # noqa: BLE001 - a partial is a guess; its final still comes
            logger.debug("A partial was not recognised: %s", type(exc).__name__)
            return
        if not result or not result.get("text") or self._segmenter.utterance != utterance:
            return
        self._revision += 1
        message = {"type": "partial", "utterance": utterance, "revision": self._revision, "text": result["text"]}
        await self._channel.send(message, still=lambda: self._segmenter.utterance == utterance)

    async def close(self) -> None:
        """Stop waiting for the partial in flight; a running inference finishes unread."""
        _open_guessers.discard(self)
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
