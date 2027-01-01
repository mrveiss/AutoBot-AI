# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The audio collector reaches the voice system through its accessor and reports its command history (#23351)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import voice_processing_system
from context_aware_decision.collectors import audio as audio_collector
from context_aware_decision.collectors.audio import AudioContextCollector
from voice_processing.models import VoiceCommandAnalysis
from voice_processing.system import VoiceProcessingSystem
from voice_processing.types import VoiceCommand


def _bare_system() -> VoiceProcessingSystem:
    """A real VoiceProcessingSystem without the speech engines, which the history path does not use."""
    system = VoiceProcessingSystem.__new__(VoiceProcessingSystem)
    system.speech_recognition = SimpleNamespace(can_transcribe_commands=lambda: False)
    system.tts_engine = SimpleNamespace(available=False)
    system.voice_command_history = []
    system.max_history = 20
    return system


def _analysis(command_id: str) -> VoiceCommandAnalysis:
    return VoiceCommandAnalysis(
        command_id=command_id,
        command_type=VoiceCommand.NAVIGATION,
        intent="open_settings",
        entities={},
        parameters={},
        confidence=0.9,
        suggested_actions=[],
        requires_confirmation=False,
        context_needed=False,
        metadata={"timestamp": 1},
    )


@pytest.fixture
def voice_system():
    system = _bare_system()
    voice_processing_system.get_voice_processing_system.set_for_test(system)
    yield system
    voice_processing_system.get_voice_processing_system.reset()


def _history_elements(elements):
    return [e for e in elements if e.metadata.get("type") == "command_history"]


def test_the_collector_returns_command_history_after_a_recorded_voice_command(voice_system):
    voice_system._update_command_history(_analysis("cmd-1"))
    history = _history_elements(asyncio.run(AudioContextCollector().collect()))
    assert len(history) == 1
    assert [entry["command_id"] for entry in history[0].content] == ["cmd-1"]


def test_no_recorded_command_means_no_command_history_element(voice_system):
    assert _history_elements(asyncio.run(AudioContextCollector().collect())) == []


def _collect_failing(collector, error):
    with patch.object(voice_processing_system, "get_voice_processing_system", side_effect=error):
        return asyncio.run(collector.collect())


def test_an_unreachable_voice_system_yields_an_explicit_audio_unavailable_element():
    with patch.object(audio_collector, "logger"):
        (element,) = _collect_failing(AudioContextCollector(), RuntimeError("boom"))
    assert element.metadata["type"] == "audio_unavailable"
    assert element.content == {"available": False, "cause": "RuntimeError"}


def test_the_warning_fires_once_per_cause_and_again_after_recovery(voice_system):
    collector = AudioContextCollector()
    with patch.object(audio_collector, "logger") as logger:
        _collect_failing(collector, RuntimeError("boom"))
        _collect_failing(collector, RuntimeError("boom"))
        assert (logger.warning.call_count, logger.debug.call_count) == (1, 1)
        _collect_failing(collector, ImportError("gone"))
        assert logger.warning.call_count == 2
        asyncio.run(collector.collect())  # reachable again (the fixture's system)
        _collect_failing(collector, ImportError("gone"))
        assert logger.warning.call_count == 3


def test_a_cause_that_comes_back_before_recovery_does_not_warn_again():
    collector = AudioContextCollector()
    with patch.object(audio_collector, "logger") as logger:
        _collect_failing(collector, RuntimeError("boom"))
        _collect_failing(collector, ImportError("gone"))
        _collect_failing(collector, RuntimeError("boom"))
    assert (logger.warning.call_count, logger.debug.call_count) == (2, 1)
