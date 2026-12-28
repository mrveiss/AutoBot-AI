# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one place speech AutoBot synthesizes is marked as synthetic (#23316).

Every synthesis route (``/voice/speak``, ``/voice/synthesize``, ``/voice/clone-voice`` and the voice WebSocket's
``tts_start`` event) marks its output through :func:`mark_synthetic`, so a listener's player, a recording or a
downstream system can tell generated speech from a person's.
"""

from __future__ import annotations

from collections.abc import MutableMapping

#: The marker's name: an HTTP response header, and the same key on a WebSocket event.
SYNTHETIC_AUDIO_HEADER = "X-Synthetic-Audio"
#: The marker's value: the audio was generated, not recorded.
SYNTHETIC_AUDIO_VALUE = "ai-generated"


def mark_synthetic(target: MutableMapping[str, str]) -> MutableMapping[str, str]:
    """Mark *target* (a response's ``headers``, or a WebSocket event dict) as carrying synthetic speech."""
    target[SYNTHETIC_AUDIO_HEADER] = SYNTHETIC_AUDIO_VALUE
    return target
