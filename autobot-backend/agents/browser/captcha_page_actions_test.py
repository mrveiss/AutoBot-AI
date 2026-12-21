# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for writing solver output into a page (#23523, #23522)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from agents.browser.captcha_page_actions import fill_text_answer, inject_recaptcha_token

HOSTILE = '";alert(1);"'


@pytest.mark.asyncio
async def test_hostile_token_is_passed_as_argument_not_source():
    page = MagicMock()
    page.evaluate = AsyncMock()
    await inject_recaptcha_token(page, HOSTILE)
    first = page.evaluate.await_args_list[0]
    assert first.args[1] == HOSTILE
    assert HOSTILE not in first.args[0]
    assert "(t) =>" in first.args[0]
    assert all(HOSTILE not in call.args[0] for call in page.evaluate.await_args_list)


@pytest.mark.asyncio
async def test_fill_text_answer_fills_first_matching_input_and_submits():
    page = MagicMock()
    page.query_selector = AsyncMock(side_effect=[None, object()])
    page.fill = AsyncMock()
    page.keyboard.press = AsyncMock()
    assert await fill_text_answer(page, "42", ["#a", "#b"]) is True
    page.fill.assert_awaited_once_with("#b", "42")
    page.keyboard.press.assert_awaited_once_with("Enter")


@pytest.mark.asyncio
async def test_fill_text_answer_reports_no_input():
    page = MagicMock()
    page.query_selector = AsyncMock(return_value=None)
    page.fill = AsyncMock()
    assert await fill_text_answer(page, "42", ["#a"]) is False
    page.fill.assert_not_awaited()
