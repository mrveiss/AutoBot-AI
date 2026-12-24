# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Play synthesized audio on this host's own audio device (#23678)."""

import io
import threading
from typing import Optional

from autobot_shared.env_utils import env_registered
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: sounddevice plays on one shared stream: a second ``play`` would cut off the first and report both as played.
_playing = threading.Lock()

#: Longest a call waits for the running playback before it reports busy, so a hung device cannot pile up threads.
_PLAYBACK_WAIT_SECONDS = env_registered("AUTOBOT_PLAYBACK_WAIT_SECONDS", positive_finite=True)


def play_audio(audio: bytes) -> Optional[bool]:
    """Play WAV (or any format libsndfile reads) bytes to the end, one call at a time.

    True when played, False when this host cannot play it, None when other audio still held the device after
    ``AUTOBOT_PLAYBACK_WAIT_SECONDS``: a caller must then not start another engine over it. BLOCKING.
    """
    try:
        import sounddevice as sd
        import soundfile as sf

        data, sample_rate = sf.read(io.BytesIO(audio), dtype="float32")
        if not _playing.acquire(timeout=_PLAYBACK_WAIT_SECONDS):
            logger.warning("Server-side playback is busy: earlier audio is still playing")
            return None
        try:
            sd.play(data, sample_rate)
            sd.wait()
        finally:
            _playing.release()
    except ImportError as exc:
        logger.warning("Server-side playback is not available: install sounddevice and soundfile (%s)", exc)
        return False
    except Exception as exc:  # no device, or unreadable audio
        logger.warning("Server-side audio playback failed: %s", exc)
        return False
    return True
