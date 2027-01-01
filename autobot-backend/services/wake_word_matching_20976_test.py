# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What counts as addressing AutoBot: which forms, after which marks, at what cost (#20976)."""

from unittest.mock import patch

import pytest

from services import wake_word_matching
from services.wake_word_matching import command_after

_WORDS = ["hey autobot", "autobot"]


@pytest.mark.parametrize(
    ("text", "command"),
    [
        ("We met Mr. Otto Bot yesterday", None),
        ("Otto Bot, what time is it", "what time is it"),
        ("That is done. AutoBot, what time is it", "what time is it"),
        ("\u1794\u17b6\u1791\u17d4 AutoBot what time is it", "what time is it"),
        ("\u101f\u102f\u1010\u103a\u104b AutoBot what time is it", "what time is it"),
        ("AutoBot\u17d4 what time is it", "what time is it"),
    ],
)
def test_what_is_addressed(text, command):
    assert command_after(text, _WORDS) == command


def test_a_run_of_hesitations_is_walked_once():
    walk = wake_word_matching._past_hesitations
    with patch.object(wake_word_matching, "_past_hesitations", side_effect=walk) as walked:
        assert command_after("um. " * 2500, _WORDS) is None
    assert walked.call_count == 1
