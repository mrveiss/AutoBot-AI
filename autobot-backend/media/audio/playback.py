# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Play synthesized audio on this host's own audio device (#23678)."""

import io

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


def play_audio(audio: bytes) -> bool:
    """Play WAV (or any format libsndfile reads) bytes; False when this host cannot. BLOCKING."""
    try:
        import sounddevice as sd
        import soundfile as sf

        data, sample_rate = sf.read(io.BytesIO(audio), dtype="float32")
        sd.play(data, sample_rate)
        sd.wait()
    except ImportError as exc:
        logger.warning("Server-side playback is not available: install sounddevice and soundfile (%s)", exc)
        return False
    except Exception as exc:  # no device, or unreadable audio
        logger.warning("Server-side audio playback failed: %s", exc)
        return False
    return True
