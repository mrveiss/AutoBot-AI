# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""This server's recognition of a clip, handed by the channel routes to ``services/channel_voice_note.py`` (#23107).

A service does not import the API layer (#22290), so the routes pass it in.
"""


async def recognise_here(audio: bytes, mime: str) -> dict:
    """The words of *audio* by this server's engine, as ``/voice/transcribe`` gets them; no language is named."""
    from api.voice import _transcribe_with_whisper  # the voice routes' import chain is heavy

    return await _transcribe_with_whisper(audio, mime)
