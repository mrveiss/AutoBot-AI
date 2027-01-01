# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where an utterance starts and ends in audio that is still arriving (#22986).

The same Silero model and threshold as the scan of a whole recording (``speech_detection``), one model per stream,
because it keeps state between frames. It is fed 16 kHz mono 16-bit PCM and answers with events; nothing but the
utterance in hand and a short lead-in before it is kept. It runs on threads of its own, so that a long scan of a
recording cannot hold up a live stream; a stream's model is loaded on a further thread of its own, so that opening
one stream does not stall the others.
"""

import asyncio
import math
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, List, Optional

import numpy as np

from autobot_shared.audio_params import STT_SAMPLE_RATE
from autobot_shared.env_registry import env
from autobot_shared.ssot_constants import VoiceRecognitionConfig
from voice_processing import speech_detection

#: Samples the model takes at once at 16 kHz.
WINDOW_SAMPLES = 512
_WINDOW_BYTES = WINDOW_SAMPLES * 2
_WINDOW_MS = WINDOW_SAMPLES * 1000 // STT_SAMPLE_RATE
PCM_BYTES_PER_SECOND = STT_SAMPLE_RATE * 2

#: The silence that ends an utterance: the page's tolerance, held to the range the page itself allows.
MIN_SILENCE_MS, MAX_SILENCE_MS = 500, 3000
DEFAULT_SILENCE_MS = int(VoiceRecognitionConfig.PAUSE_THRESHOLD * 1000)
MIN_SPEECH_MS = env("AUTOBOT_VOICE_INGEST_MIN_SPEECH_MS")
PRE_ROLL_MS = env("AUTOBOT_VOICE_INGEST_PRE_ROLL_MS")
MAX_UTTERANCE_SECONDS = env("AUTOBOT_VOICE_INGEST_MAX_UTTERANCE_SECONDS")

SPEECH_START, SPEECH_CANCEL, SPEECH_END = "speech_start", "speech_cancel", "speech_end"

_live_detection = ThreadPoolExecutor(
    max_workers=env("AUTOBOT_VOICE_INGEST_DETECT_THREADS"), thread_name_prefix="speech-stream"
)
#: One: loads take the same lock, so more threads would only wait on it.
_model_loading = ThreadPoolExecutor(max_workers=1, thread_name_prefix="speech-model-load")


@dataclass(frozen=True)
class SpeechEvent:
    """One change in what is heard. ``audio`` is filled on an end only; ``cut`` says the length cap ended it."""

    kind: str
    utterance: int
    audio: bytes = b""
    cut: bool = False


class LiveSpeechModel:
    """One stream's Silero model, as a probability per window."""

    def __init__(self, model: Any) -> None:
        self._model = model

    def __call__(self, window: np.ndarray) -> float:
        import torch

        return float(self._model(torch.from_numpy(window), STT_SAMPLE_RATE).item())

    def reset(self) -> None:
        self._model.reset_states()


def clamp_silence_ms(silence_ms: Optional[int]) -> int:
    """*silence_ms* within the allowed range; the default when none was given."""
    if silence_ms is None:
        return DEFAULT_SILENCE_MS
    return min(MAX_SILENCE_MS, max(MIN_SILENCE_MS, silence_ms))


class SpeechSegmenter:
    """The utterances of one stream. Not thread safe: one call at a time."""

    def __init__(self, model: Any, silence_ms: Optional[int] = None) -> None:
        self.silence_ms = clamp_silence_ms(silence_ms)
        self._model = model
        self._rest = bytearray()
        self._pre_roll: deque = deque(maxlen=math.ceil(PRE_ROLL_MS / _WINDOW_MS))
        self._count = 0
        self._clear_utterance()

    def _clear_utterance(self) -> None:
        self._audio: Optional[bytearray] = None
        self._voiced_ms = self._silent_ms = self._needed_ms = 0

    @property
    def utterance(self) -> Optional[int]:
        """The number of the utterance being spoken; None between utterances."""
        return None if self._audio is None else self._count

    @property
    def seconds(self) -> float:
        """How much audio the utterance being spoken holds."""
        return len(self._audio or b"") / PCM_BYTES_PER_SECOND

    def audio(self) -> bytes:
        """A copy of the utterance so far."""
        return bytes(self._audio or b"")

    async def hear(self, pcm: bytes) -> List[SpeechEvent]:
        """:meth:`feed` on the live detection threads."""
        return await asyncio.get_running_loop().run_in_executor(_live_detection, self.feed, pcm)

    def feed(self, pcm: bytes) -> List[SpeechEvent]:
        """What changed with *pcm*, which may end in part of a window. BLOCKING."""
        self._rest += pcm
        events: List[SpeechEvent] = []
        while len(self._rest) >= _WINDOW_BYTES:
            window = bytes(self._rest[:_WINDOW_BYTES])
            del self._rest[:_WINDOW_BYTES]
            events += self._window(window)
        return events

    def _window(self, window: bytes) -> List[SpeechEvent]:
        samples = np.frombuffer(window, dtype="<i2").astype(np.float32) / 32768.0
        speech = self._model(samples) >= speech_detection.SPEECH_THRESHOLD
        if self._audio is None:
            if not speech:
                self._pre_roll.append(window)
                return []
            return [self._start(b"".join(self._pre_roll) + window, _WINDOW_MS, MIN_SPEECH_MS)]
        self._audio += window
        self._voiced_ms += _WINDOW_MS if speech else 0
        self._silent_ms = 0 if speech else self._silent_ms + _WINDOW_MS
        if self._silent_ms >= self.silence_ms:
            return [self._finish()]
        if len(self._audio) + _WINDOW_BYTES > MAX_UTTERANCE_SECONDS * PCM_BYTES_PER_SECOND:
            # The next one starts at once, so a person still talking stays "speaking"; any voice in it counts.
            return [self._finish(cut=True), self._start(b"", 0, _WINDOW_MS)]
        return []

    def _start(self, audio: bytes, voiced_ms: int, needed_ms: int) -> SpeechEvent:
        self._count += 1
        self._audio = bytearray(audio)
        self._voiced_ms, self._silent_ms, self._needed_ms = voiced_ms, 0, needed_ms
        self._pre_roll.clear()
        return SpeechEvent(SPEECH_START, self._count)

    def _finish(self, cut: bool = False) -> SpeechEvent:
        """End the utterance in hand; one with too little speech in it is called off instead."""
        if cut or self._voiced_ms >= self._needed_ms:
            event = SpeechEvent(SPEECH_END, self._count, bytes(self._audio or b""), cut)
        else:
            event = SpeechEvent(SPEECH_CANCEL, self._count)
        self._clear_utterance()
        return event

    def flush(self) -> List[SpeechEvent]:
        """End the utterance in hand now, with what has not filled a window yet. BLOCKING."""
        events: List[SpeechEvent] = []
        if self._audio is not None:
            self._audio += self._rest[: len(self._rest) // 2 * 2]
            events.append(self._finish())
        self._forget()
        return events

    def reset(self) -> List[SpeechEvent]:
        """Drop the utterance in hand. BLOCKING."""
        events = [] if self._audio is None else [SpeechEvent(SPEECH_CANCEL, self._count)]
        self._clear_utterance()
        self._forget()
        return events

    def _forget(self) -> None:
        self._rest.clear()
        self._pre_roll.clear()
        self._model.reset()


async def open_live_segmenter(silence_ms: Optional[int]) -> SpeechSegmenter:
    """A segmenter with a model of its own. Raises :class:`~speech_detection.SpeechDetectionUnavailable`."""
    model = await asyncio.get_running_loop().run_in_executor(_model_loading, speech_detection.new_speech_model)
    return SpeechSegmenter(LiveSpeechModel(model), silence_ms)
