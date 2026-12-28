# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How much audio a file handed to the speech engine holds, for that call's budget (#23121)."""

from __future__ import annotations

import os
import wave

from autobot_shared.audio_wav import wav_duration_seconds
from autobot_shared.env_registry import env
from media.audio.wav_reader import open_wav


def wav_seconds(path: str) -> float | None:
    """Duration of the PCM WAV at *path*, or ``None`` when it is not one (a container, or unreadable)."""
    try:
        with open_wav(path) as wav:
            return wav_duration_seconds(wav, file_bytes=os.path.getsize(path))
    except (wave.Error, EOFError, OSError):
        return None


def container_seconds_at_most(path: str) -> float | None:
    """The longest audio a compressed file of this size is taken to hold; a budget only, never a duration."""
    try:
        return os.path.getsize(path) * 8 / env("AUTOBOT_WHISPER_CONTAINER_MIN_BITS_PER_SECOND")
    except OSError:
        return None
