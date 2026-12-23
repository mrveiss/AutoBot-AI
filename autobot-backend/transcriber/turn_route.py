# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which language and provider chain each speaker turn is transcribed with (#23662)."""


class RecordingRoute:
    """Every turn follows one language: the one the user named for this run (#23663)."""

    def __init__(self, routing: str, language: str | None) -> None:
        self.recording_route = routing
        self._language = language

    async def prepare(self, turns: list) -> None:
        return None

    async def transcribe(self, registry, path: str, turn, session):
        return await registry.transcribe_with_fallback(path, self.recording_route, session)

    def language_of(self, turn) -> str | None:
        return self._language

    def speaker_languages(self) -> dict[str, str | None]:
        return {}
