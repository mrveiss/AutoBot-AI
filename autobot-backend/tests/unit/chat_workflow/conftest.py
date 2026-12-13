# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Fixtures shared by the chat-workflow unit tests."""

import pytest

from services.ai_line_enforcement import call_needs_approval


@pytest.fixture(autouse=True)
def _plan_time_without_verifier(monkeypatch):
    """The planner's card decision is the AI line alone here; the verifier's plan-time flag is its own suite (#21843).

    Unpatched, every planned ``click``/``execute_command`` would reach the real verifier, which asks whatever model
    the host has. ``test_verifier_after_approval_21843.py`` puts the real ``needs_card`` back.
    """
    monkeypatch.setattr("chat_workflow.verifier_flag.needs_card", call_needs_approval)
