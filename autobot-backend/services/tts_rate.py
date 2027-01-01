# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speaking rate of speech output (#23136).

Every provider takes a rate as a factor of the voice's own speed, within ``SPEAKING_RATE_RANGE``. The offline engine
and the voice settings count words per minute. The one mapping between them is here: the offline engine's default
rate is factor 1.0.
"""

from collections.abc import Mapping

import aiohttp

from autobot_shared.env_registry_voice import SPEAKING_RATE_RANGE
from services.offline_speech import DEFAULT_RATE

#: The worker answers this header when it applied the requested rate; must match ``tts-worker.py.j2``.
RATE_APPLIED_HEADER = "X-TTS-Rate"


class TTSRateUnsupported(RuntimeError):
    """A provider cannot change the speaking rate as asked, and says so; a worker deployed before the field cannot."""


class SpeechRateOutOfRange(ValueError):
    """A rate outside ``SPEAKING_RATE_RANGE``."""


def checked_rate(rate: float | None) -> float | None:
    """*rate* when it is None or in range, else :class:`SpeechRateOutOfRange`; NaN is in no range."""
    low, high = SPEAKING_RATE_RANGE
    if rate is None or low <= rate <= high:
        return rate
    raise SpeechRateOutOfRange(f"The speaking rate must be from {low} to {high}")


def rate_factor_from_wpm(words_per_minute: float) -> float:
    """The factor for a rate in words per minute; it may lie outside the range."""
    return words_per_minute / DEFAULT_RATE


def wpm_from_rate_factor(rate: float | None) -> int:
    """The offline engine's words per minute for a factor; None is the voice's own speed."""
    return DEFAULT_RATE if rate is None else round(DEFAULT_RATE * rate)


def _asks_for_rate(rate: float | None) -> bool:
    """1.0 is the voice's own speed, so it is not sent: any worker serves it."""
    return rate is not None and rate != 1.0


def speech_form(text: str, voice_id: str, language: str, rate: float | None) -> aiohttp.FormData:
    """The form of a synthesis request; what is empty or asks for nothing is left out. An out-of-range rate raises."""
    checked_rate(rate)
    data = aiohttp.FormData()
    data.add_field("text", text)
    if voice_id:
        data.add_field("voice_id", voice_id)
    if language:
        data.add_field("language", language)
    if _asks_for_rate(rate):
        data.add_field("rate", str(float(rate)))
    return data


def require_rate_applied(headers: Mapping[str, str], rate: float | None) -> None:
    """Raise ``TTSRateUnsupported`` when a rate was asked for and the answer does not say it was applied."""
    if _asks_for_rate(rate) and headers.get(RATE_APPLIED_HEADER) is None:
        raise TTSRateUnsupported("TTS worker ignored the speaking rate; update the speech worker")
