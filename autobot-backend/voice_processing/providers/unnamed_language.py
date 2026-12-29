# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What stands in for a language nobody chose for one piece of speech (#24187).

A provider that detects the language itself is sent such audio without one. Behind what was identified and the
language set for speech here, a page may pass its interface language as a *hint*. On this server it picks a
language's own model, when that is installed, and only that model is then given it: the default model identifies the
language itself. A provider that needs a language gets the hint last. The stored interface setting is not read: it
ships as ``en``.
"""

import re
from typing import Callable, Optional

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_hf_models import language_speech_model

logger = get_logger(__name__)

#: The one setting read; a refusal names it. It has no shipped default.
SPEECH_LANGUAGE_SETTING = "voice_interface.stt_language"
_HINT = re.compile(r"([a-z]{2,3})([-_][a-z0-9]{2,8})*", re.IGNORECASE)


def configured_speech_language() -> Optional[str]:
    """The short code set in :data:`SPEECH_LANGUAGE_SETTING`; None when it is not set."""
    from config import get_config_section

    section, key = SPEECH_LANGUAGE_SETTING.split(".")
    value = (get_config_section(section) or {}).get(key)
    return str(value).split("-")[0].strip().lower() if value else None


def hint_code(hint: str) -> str:
    """The short code of *hint* (``lv``, ``lv-LV``); "" for anything else, which is ignored."""
    match = _HINT.fullmatch((hint or "").strip())
    return match.group(1).lower() if match else ""


def model_language(language: str, hint: str = "") -> str:
    """The language that picks this server's model for speech: *language* when one was chosen. BLOCKING.

    Else the one set for speech, else *hint*, and only when that language's own model is installed; "" keeps the
    default model. That language goes to the own model only (``recorded_model.is_own_model``).
    """
    if language:
        return language
    configured = configured_speech_language()
    code, source = (configured, "speech setting") if configured else (hint_code(hint), "interface language hint")
    model = language_speech_model(code)
    if model is None:
        return ""
    from media.audio.recorded_model import installed  # here: it loads the audio stack

    if not installed(model.model_id):
        return ""
    logger.info("%s has its own speech model, named by the %s; that model is given the language", code, source)
    return code


def language_to_send(heard: str, hint: str, takes: Callable[[str], bool]) -> tuple[str, str]:
    """``(code, where it came from)`` for a provider that needs a language; ``("", "")`` when nothing decides.

    BLOCKING. *heard* is what was identified from the audio. The hint counts only when the provider *takes* it:
    nobody said it, so a provider that lacks it is told nothing and the answer is that no language is set.
    """
    if heard:
        return heard, "identified from the audio"
    if configured := configured_speech_language():
        return configured, "the speech setting"
    code = hint_code(hint)
    return (code, "the interface language") if code and takes(code) else ("", "")
