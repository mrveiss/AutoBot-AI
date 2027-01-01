# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Coqui and gTTS synthesis: the reserve engines of ``VoiceInterface.speak_with_fallback`` (#17783, #23678).

The speech client (``services/tts_client.py``) is the canonical synthesizer. These two have no production
caller and live here so one module loads them. Coqui runs on this host. gTTS SENDS THE TEXT TO GOOGLE: it is
checked against the egress policy first, and the caller offers it only when the user chose it
(``preferred_tts: gtts``), never as an automatic fallback.
"""

import asyncio
import os
import tempfile
from typing import Any

from autobot_shared.http_egress_guard import assert_egress_policy
from autobot_shared.logging_manager import get_logger
from constants.speech_constants import GOOGLE_TRANSLATE_TTS_URL
from services import speech_usage

logger = get_logger(__name__)

_coqui_models: dict[tuple[str, bool], Any] = {}


class ReserveSpeechUnavailable(RuntimeError):
    """The engine's package is not installed."""


def _coqui_model(model_name: str, use_gpu: bool) -> Any:
    """The loaded Coqui model, cached per (name, device)."""
    key = (model_name, use_gpu)
    if key not in _coqui_models:
        try:
            from TTS.api import TTS as CoquiTTS
        except ImportError as exc:
            raise ReserveSpeechUnavailable("Coqui TTS is not available: install the TTS package") from exc
        logger.info("Initializing Coqui TTS with model: %s (GPU=%s)", model_name, use_gpu)
        _coqui_models[key] = CoquiTTS(model_name, gpu=use_gpu)
    return _coqui_models[key]


def _coqui_blocking(text: str, model_name: str, use_gpu: bool) -> bytes:
    with tempfile.TemporaryDirectory() as work_dir:
        path = os.path.join(work_dir, "speech.wav")
        _coqui_model(model_name, use_gpu).tts_to_file(text=text, file_path=path)
        with open(path, "rb") as fh:
            return fh.read()


async def coqui_wav(text: str, model_name: str, use_gpu: bool = False) -> bytes:
    """Synthesize *text* with Coqui on this host; WAV bytes."""
    return await asyncio.to_thread(_coqui_blocking, text, model_name, use_gpu)


def _gtts_blocking(text: str, language: str) -> bytes:
    try:
        from gtts import gTTS
    except ImportError as exc:
        raise ReserveSpeechUnavailable("gTTS is not available: install the gtts package") from exc
    with tempfile.TemporaryDirectory() as work_dir:
        path = os.path.join(work_dir, "speech.mp3")
        speech = gTTS(text=text, lang=language)
        speech_usage.sent()
        speech.save(path)
        with open(path, "rb") as fh:
            return fh.read()


async def gtts_mp3(text: str, language: str) -> bytes:
    """Synthesize *text* with Google's gTTS service; MP3 bytes.

    Raises ``EgressBlockedError`` before anything is sent when the egress policy refuses the destination.
    """
    await assert_egress_policy(GOOGLE_TRANSLATE_TTS_URL)
    with speech_usage.metered(speech_usage.SpeechCall(speech_usage.OUTPUT, "gTTS", characters=len(text))):
        return await asyncio.to_thread(_gtts_blocking, text, language)
