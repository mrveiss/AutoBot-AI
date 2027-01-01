# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Audio Context Collector

Specialized collector for audio/voice context information.

Part of Issue #381 - God Class Refactoring
"""

import asyncio
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger

from ..models import ContextElement
from ..time_provider import TimeProvider
from ..types import ContextType

logger = get_logger(__name__)


class AudioContextCollector:
    """Specialized collector for audio/voice context information."""

    def __init__(self):
        """Initialize audio context collector with time provider."""
        self.time_provider = TimeProvider()
        # Causes already warned about since the voice system was last reachable: once per cause (#23351).
        self._unavailable_causes: set[str] = set()

    async def collect(self) -> List[ContextElement]:
        """Collect audio/voice context; an unreachable voice system yields an explicit audio-unavailable element."""
        try:
            from voice_processing_system import get_voice_processing_system

            voice_system = get_voice_processing_system()
            voice_status = await asyncio.to_thread(voice_system.get_system_status)  # reads the speech choice
            command_history = voice_system.get_command_history(limit=5)
        except Exception as e:
            return [self._audio_unavailable(e)]

        self._unavailable_causes.clear()
        audio_elements = []
        if voice_status.get("recent_activity"):
            audio_elements.append(self._create_voice_activity_context(voice_status["recent_activity"]))
        if command_history:
            audio_elements.append(self._create_command_history_context(command_history))
        return audio_elements

    def _audio_unavailable(self, error: Exception) -> ContextElement:
        """Log the failure (warning on a new cause, debug on a repeat) and describe it to the caller."""
        cause = type(error).__name__
        log = logger.debug if cause in self._unavailable_causes else logger.warning
        log("Audio context collector cannot reach the voice processing system: %s: %s", cause, error)
        self._unavailable_causes.add(cause)
        return ContextElement(
            context_id=f"audio_unavailable_{self.time_provider.current_timestamp_millis()}",
            context_type=ContextType.AUDIO,
            content={"available": False, "cause": cause},
            confidence=1.0,
            relevance_score=0.3,
            timestamp=self.time_provider.current_timestamp(),
            source="voice_processing_system",
            metadata={"type": "audio_unavailable"},
        )

    def _create_voice_activity_context(self, recent_activity: Dict[str, Any]) -> ContextElement:
        """Create context element for voice activity."""
        return ContextElement(
            context_id=f"voice_activity_{self.time_provider.current_timestamp_millis()}",
            context_type=ContextType.AUDIO,
            content=recent_activity,
            confidence=0.8,
            relevance_score=0.7,
            timestamp=self.time_provider.current_timestamp(),
            source="voice_processing_system",
            metadata={"type": "voice_activity"},
        )

    def _create_command_history_context(self, command_history: List[Dict[str, Any]]) -> ContextElement:
        """Create context element for command history."""
        return ContextElement(
            context_id=f"voice_history_{self.time_provider.current_timestamp_millis()}",
            context_type=ContextType.HISTORICAL,
            content=command_history,
            confidence=0.9,
            relevance_score=0.6,
            timestamp=self.time_provider.current_timestamp(),
            source="voice_processing_system",
            metadata={"type": "command_history", "count": len(command_history)},
        )
