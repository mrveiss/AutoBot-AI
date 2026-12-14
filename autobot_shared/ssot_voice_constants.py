# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Voice command-analysis constants that ``ssot_constants`` does not own (#18640).

The voice block of ``ssot_constants`` owns the automation patterns, the
high-risk intent set and the three entity regexes. The remaining values the
voice NLP and safety gate read lived only as empty placeholders in
``voice_processing/constants.py``; their real values (recovered from the
pre-#7440 constants module) live here so every voice reader gets the same
definition. ``voice_processing/constants.py`` re-exports both modules.

``ssot_constants.py`` is over the file-size ceiling and may only shrink, so
these sit in their own module rather than growing it.
"""

import re
from typing import FrozenSet, List, Tuple

NAVIGATION_INTENT_PATTERNS: List[Tuple[str, str]] = [
    (r"(?i)go to|navigate", "navigate_to"),
    (r"(?i)back", "navigate_back"),
    (r"(?i)search", "search_content"),
]

QUERY_INTENT_PATTERNS: List[Tuple[str, str]] = [
    (r"(?i)what", "what_query"),
    (r"(?i)how", "how_query"),
    (r"(?i)status", "status_query"),
]

CONTEXT_DEPENDENT_INTENTS: FrozenSet[str] = frozenset({"click_element", "type_text", "scroll_page", "navigate_to"})

# Intents that need the current screen state before they can run.
SCREEN_STATE_INTENTS: FrozenSet[str] = frozenset({"click_element", "type_text"})

# Values of the voice ``VoiceCommand`` enum whose commands are always high risk.
# The enum itself is backend-local; ``voice_processing/constants.py`` maps these
# names onto it as ``HIGH_RISK_COMMAND_TYPES``.
HIGH_RISK_COMMAND_NAMES: FrozenSet[str] = frozenset({"system", "takeover"})

DIRECTION_RE = re.compile(r"(?i)\b(up|down|left|right|top|bottom|center)\b")

APP_PATTERNS_RE = [
    re.compile(r"(?i)\b(chrome|firefox|safari|edge|browser)\b"),
    re.compile(r"(?i)\b(notepad|word|excel|powerpoint)\b"),
    re.compile(r"(?i)\b(calculator|terminal|cmd|console)\b"),
]
