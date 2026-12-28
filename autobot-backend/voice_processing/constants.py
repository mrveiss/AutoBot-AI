# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Voice Processing Constants

Re-exports only (#18640). The values are owned by
``autobot_shared.ssot_constants`` (voice block) and
``autobot_shared.ssot_voice_constants``; this module must not define any
constant those modules own (pinned by
``repo_tests/voice_constants_single_home_18640_test.py``). Import directly from
the shared modules in new code.
"""

from autobot_shared.ssot_constants import (  # noqa: F401
    AUTOMATION_INTENT_PATTERNS,
    HIGH_RISK_INTENTS,
    NUMBER_RE,
    QUOTED_TEXT_RE,
    URL_RE,
    match_intent_from_patterns,
)
from autobot_shared.ssot_voice_constants import (  # noqa: F401
    APP_PATTERNS_RE,
    CONTEXT_DEPENDENT_INTENTS,
    DIRECTION_RE,
    HIGH_RISK_COMMAND_NAMES,
    NAVIGATION_INTENT_PATTERNS,
    QUERY_INTENT_PATTERNS,
    SCREEN_STATE_INTENTS,
)

from .types import VoiceCommand

# The enum is backend-local, so only this mapping lives here (no SSOT twin).
HIGH_RISK_COMMAND_TYPES = frozenset(VoiceCommand(name) for name in HIGH_RISK_COMMAND_NAMES)
