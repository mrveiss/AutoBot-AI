# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Cache-read prices of the current Claude generation match the provider's pricing page."""

import pytest

from autobot_shared.ssot_claude_models import CLAUDE_FABLE, CLAUDE_HAIKU, CLAUDE_OPUS, CLAUDE_SONNET
from llm_shared.pricing.anthropic_source import _CURRENT_CACHE_READ_PER_1M


def test_current_generation_cache_read_prices_are_stated_not_unknown():
    prices = _CURRENT_CACHE_READ_PER_1M
    assert prices[CLAUDE_FABLE] == pytest.approx(0.20)
    assert prices[CLAUDE_OPUS] == pytest.approx(0.20)
    assert prices[CLAUDE_SONNET] == pytest.approx(0.10)
    assert prices[CLAUDE_HAIKU] == pytest.approx(0.01)
