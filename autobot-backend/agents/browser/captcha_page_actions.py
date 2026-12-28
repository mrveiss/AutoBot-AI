# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one place a CAPTCHA solver's answer is written into a page (#23522, #23523).

Solver output is data, never script source: every value reaches the page as an
argument to ``page.evaluate`` or ``page.fill``, never through string building.
"""

from __future__ import annotations

from typing import Any, Iterable

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

# Constant script: the token arrives as the ``t`` argument, so it cannot break out of a literal.
_JS_SET_RECAPTCHA_RESPONSE = "(t) => { document.getElementById('g-recaptcha-response').value = t; }"
_JS_RECAPTCHA_CALLBACK = "if(window.captchaCallback) window.captchaCallback();"


async def inject_recaptcha_token(page: Any, token: str) -> None:
    """Set the reCAPTCHA response field to *token* (an evaluate argument), then fire the page callback."""
    await page.evaluate(_JS_SET_RECAPTCHA_RESPONSE, token)
    await page.evaluate(_JS_RECAPTCHA_CALLBACK)


async def fill_text_answer(page: Any, answer: str, selectors: Iterable[str]) -> bool:
    """Fill *answer* into the first CAPTCHA input matching *selectors* and submit with Enter.

    Returns:
        True when an input was found and filled, False when none matched.
    """
    for selector in selectors:
        if await page.query_selector(selector):
            await page.fill(selector, answer)
            await page.keyboard.press("Enter")
            return True
    logger.info("fill_text_answer: no CAPTCHA input matched")
    return False
