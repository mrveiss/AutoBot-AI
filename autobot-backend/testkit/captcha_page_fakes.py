# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Shared helpers for the solve-first CAPTCHA tests (#23522): fake page, bounded poll, production loop."""

from __future__ import annotations

import asyncio
from typing import Callable
from unittest.mock import AsyncMock, MagicMock

from agents.browser import captcha_solve_first as sf
from services.captcha_human_loop import CaptchaHumanLoop, get_captcha_human_loop

TEXT_HTML = "<div class='captcha'>Type the letters you see</div>"
MATH_HTML = "<form><div class='captcha'>What is 3 + 4 = ?</div><input name='captcha'></form>"
PAGE_URL = "https://example.com/"


async def wait_until(predicate: Callable[[], bool], timeout: float = 2.0, interval: float = 0.01) -> None:
    """Poll *predicate* until true or the deadline passes (no fixed sleeps)."""
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    raise AssertionError(f"condition not met within {timeout}s")


def make_page(html: str, *, cleared: bool = True) -> MagicMock:
    """A fake Playwright page; ``evaluate`` reports the widget present unless *cleared*."""
    page = MagicMock()
    page.url = PAGE_URL
    page.content = AsyncMock(return_value=html)
    page.evaluate = AsyncMock(return_value=not cleared)
    element = MagicMock()
    element.screenshot = AsyncMock(return_value=b"png")  # the contract extract_captcha_image calls
    page.query_selector = AsyncMock(return_value=element)
    page.fill = AsyncMock()
    page.keyboard.press = AsyncMock()
    page.screenshot = AsyncMock(return_value=b"png")
    return page


def evaluated_scripts(page: MagicMock) -> list:
    """The first argument of every ``page.evaluate`` call."""
    return [call.args[0] for call in page.evaluate.await_args_list]


def install_production_loop(monkeypatch):
    """The real singleton with its default OCR auto-solve enabled; only the OCR result is forced to fail."""
    monkeypatch.setattr("services.captcha_human_loop._captcha_human_loop", None)
    monkeypatch.setattr("services.captcha_human_loop.publish_event", AsyncMock())
    ocr = AsyncMock(return_value=None)
    monkeypatch.setattr(CaptchaHumanLoop, "_attempt_auto_solve", ocr)
    loop = get_captcha_human_loop()
    assert loop.enable_auto_solve is True
    sf._escalations.clear()
    return loop, ocr


def cancel_escalations() -> None:
    """Teardown: cancel any escalation a test left running."""
    for task in list(sf._escalations.values()):
        task.cancel()
    sf._escalations.clear()
