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
    the host has. ``test_verifier_after_approval_21843.py`` calls ``verifier_flag.needs_card`` itself, which this
    does not touch.

    Directory-wide on purpose: a per-file opt-in would be forgotten by the next graph test, whose planned sensitive
    call would then ask a real model.
    """
    monkeypatch.setattr("chat_workflow.graph.needs_card", call_needs_approval)
