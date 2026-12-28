# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The language set for speech here, for audio nobody named and no one could identify (#24187).

A provider that detects the language itself is sent such audio without one. The others need a language, and only
the one set for speech counts. The interface's language is not read: it ships as ``en``, and a stored ``en`` cannot be
told from that default, so sending it would have other languages heard as English.
"""

from typing import Optional

#: The one setting read; a refusal names it. It has no shipped default.
SPEECH_LANGUAGE_SETTING = "voice_interface.stt_language"


def configured_speech_language() -> Optional[str]:
    """The short code set in :data:`SPEECH_LANGUAGE_SETTING`; None when it is not set."""
    from config import get_config_section

    section, key = SPEECH_LANGUAGE_SETTING.split(".")
    value = (get_config_section(section) or {}).get(key)
    return str(value).split("-")[0].strip().lower() if value else None
