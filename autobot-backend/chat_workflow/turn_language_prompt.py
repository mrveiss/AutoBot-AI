# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A voice turn's language in the chat turn (#20113): which one the reply is in, and what is stored with the message.

The page sends ``turn_language`` in the request context. Only a short language code is taken. A request without one
is left as it is.
"""

from __future__ import annotations

from typing import Any, Optional

_SOURCES = ("spoken", "carried", "preference", "named")


def voice_turn_code(context: Optional[dict]) -> str:
    """The turn's language from *context*; "" when it names none, or not as a language code."""
    from voice_processing.providers.unnamed_language import hint_code  # function-local: voice imports are heavy

    value = (context or {}).get("turn_language")
    return hint_code(value) if isinstance(value, str) else ""


def request_language(context: Optional[dict]) -> Any:
    """The language the reply is asked in: the voice turn's, else the request's own."""
    return voice_turn_code(context) or (context or {}).get("language")


def voice_turn_stamp(context: Optional[dict]) -> dict:
    """What is stored with the person's message of a voice turn; empty for any other."""
    code = voice_turn_code(context)
    if not code:
        return {}
    source = (context or {}).get("turn_language_source")
    return {"turn_language": code, **({"turn_language_source": source} if source in _SOURCES else {})}


def with_turn_language(system_prompt: str, context: Optional[dict]) -> str:
    """*system_prompt* with the line naming this turn's language, English included.

    After the stable text: earlier turns in another language would otherwise pull the reply back.
    """
    code = voice_turn_code(context)
    if not code:
        return system_prompt
    from prompt_manager import SUPPORTED_LANGUAGES

    name = SUPPORTED_LANGUAGES.get(code, code)
    return (
        f"{system_prompt}\n\n**This turn's language:** {name} ({code}). "
        f"Write your reply to this message in {name}, whatever language earlier turns used."
    )
