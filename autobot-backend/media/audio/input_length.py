# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How much audio a PCM WAV holds (#23121)."""

from __future__ import annotations

import os
import wave

from autobot_shared.audio_wav import wav_duration_seconds
from media.audio.wav_reader import open_wav


def wav_seconds(path: str) -> float | None:
    """Duration of the PCM WAV at *path*, or ``None`` when it is not one (a container, or unreadable)."""
    try:
        with open_wav(path) as wav:
            return wav_duration_seconds(wav, file_bytes=os.path.getsize(path))
    except (wave.Error, EOFError, OSError):
        return None
