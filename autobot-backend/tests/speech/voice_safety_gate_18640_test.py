# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The voice safety gate reads the SSOT values, not placeholders (#18640)."""

import asyncio

import pytest

from autobot_shared import ssot_constants, ssot_voice_constants
from voice_processing import constants
from voice_processing.models import VoiceCommandAnalysis
from voice_processing.nlp_processor import NaturalLanguageProcessor
from voice_processing.system import VoiceProcessingSystem
from voice_processing.types import VoiceCommand

_SSOT_REEXPORTS = {
    "AUTOMATION_INTENT_PATTERNS": ssot_constants,
    "HIGH_RISK_INTENTS": ssot_constants,
    "NUMBER_RE": ssot_constants,
    "QUOTED_TEXT_RE": ssot_constants,
    "URL_RE": ssot_constants,
    "APP_PATTERNS_RE": ssot_voice_constants,
    "CONTEXT_DEPENDENT_INTENTS": ssot_voice_constants,
    "DIRECTION_RE": ssot_voice_constants,
    "NAVIGATION_INTENT_PATTERNS": ssot_voice_constants,
    "QUERY_INTENT_PATTERNS": ssot_voice_constants,
    "SCREEN_STATE_INTENTS": ssot_voice_constants,
}


@pytest.mark.parametrize("name, owner", sorted(_SSOT_REEXPORTS.items()))
def test_every_constant_is_the_ssot_object(name, owner):
    assert getattr(constants, name) is getattr(owner, name)


def test_high_risk_command_types_are_the_ssot_names_as_enum_members():
    assert constants.HIGH_RISK_COMMAND_TYPES == {VoiceCommand.SYSTEM, VoiceCommand.TAKEOVER}


@pytest.mark.parametrize(
    "intent", ["shutdown", "restart", "delete", "uninstall", "request_manual_control", "emergency"]
)
def test_a_high_risk_intent_now_requires_confirmation(intent):
    nlp = NaturalLanguageProcessor()
    assert asyncio.run(nlp._requires_confirmation(VoiceCommand.CONTROL, intent, {})) is True


def test_contrast_a_benign_intent_does_not_require_confirmation():
    nlp = NaturalLanguageProcessor()
    assert asyncio.run(nlp._requires_confirmation(VoiceCommand.CONTROL, "scroll_page", {})) is False


def test_entity_extraction_runs_on_real_patterns():
    entities = asyncio.run(
        NaturalLanguageProcessor()._extract_entities(
            'open chrome 3 times scroll down "hi" https://x.test/a', VoiceCommand.AUTOMATION
        )
    )
    assert entities["numbers"] == [3]
    assert entities["applications"] == ["chrome"]
    assert entities["directions"] == ["down"]
    assert entities["quoted_text"] == ["hi"]
    assert entities["urls"] == ["https://x.test/a"]


def _analysis(command_type, intent, confidence=0.95):
    return VoiceCommandAnalysis("c", command_type, intent, {}, {}, confidence, [], False, False)


@pytest.mark.parametrize(
    "command_type, intent, expected",
    [
        (VoiceCommand.SYSTEM, "x", "high"),
        (VoiceCommand.CONTROL, "shutdown_now", "high"),
        (VoiceCommand.CONTROL, "scroll_page", "low"),
    ],
)
def test_risk_assessment_uses_the_real_sets(command_type, intent, expected):
    system = VoiceProcessingSystem.__new__(VoiceProcessingSystem)
    assert asyncio.run(system._assess_risk_level(_analysis(command_type, intent))) == expected


def test_a_matched_command_name_resolves_to_the_enum_member():
    """#23113: the pattern keys are lowercase, like the enum values; ``.upper()`` raised ValueError on every match."""
    nlp = NaturalLanguageProcessor()
    nlp.command_patterns = {"navigation": {"patterns": [r"\bgo to\b"]}}
    command, confidence = asyncio.run(nlp._classify_command_type("go to settings"))
    assert (command, confidence) == (VoiceCommand.NAVIGATION, 1.0)


@pytest.mark.parametrize("name", ["NAVIGATION", "Navigation", " navigation "])
def test_a_differently_cased_command_name_still_resolves_to_the_enum_member(name):
    """#23113 AC1: the lookup is case-normalised to the enum's own (lowercase) casing."""
    nlp = NaturalLanguageProcessor()
    nlp.command_patterns = {name: {"patterns": [r"\bgo to\b"]}}
    command, confidence = asyncio.run(nlp._classify_command_type("go to settings"))
    assert (command, confidence) == (VoiceCommand.NAVIGATION, 1.0)


def test_contrast_an_unknown_command_name_is_no_command_not_a_raised_error():
    nlp = NaturalLanguageProcessor()
    nlp.command_patterns = {"not_a_command": {"patterns": [r"\bgo to\b"]}}
    command, confidence = asyncio.run(nlp._classify_command_type("go to settings"))
    assert (command, confidence) == (VoiceCommand.UNKNOWN, 0.0)


@pytest.mark.parametrize("intent", ["navigate_to", "scroll_page", "click_element", "type_text"])
def test_a_context_dependent_intent_needs_context_only_when_none_is_passed(intent):
    nlp = NaturalLanguageProcessor()
    assert intent in constants.CONTEXT_DEPENDENT_INTENTS
    assert asyncio.run(nlp._needs_context(VoiceCommand.NAVIGATION, intent, {}, None)) is True
    assert asyncio.run(nlp._needs_context(VoiceCommand.NAVIGATION, intent, {}, {"screen": "home"})) is False


def test_contrast_an_intent_outside_the_context_set_never_needs_context():
    nlp = NaturalLanguageProcessor()
    assert asyncio.run(nlp._needs_context(VoiceCommand.QUERY, "information_query", {}, None)) is False
