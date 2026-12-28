# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the backend does for a worker-run ``browser_mcp`` call: it takes the rate-limit slot (#24191).

A worker is started without Redis settings. The slot is taken here, before the call is sent, and the verdict
goes with it; a call that arrives without one is refused.
"""

from __future__ import annotations

from typing import Any, Dict

from api import browser_mcp as browser
from services.worker_call_context import RATE_SLOT_KEY, declare_call_context

#: Every tool whose handler takes a slot.
RATE_LIMITED_TOOLS = (
    "browser_state",
    "click",
    "click_index",
    "evaluate",
    "fill",
    "fill_index",
    "get_attribute",
    "get_text",
    "hover",
    "hover_index",
    "intercept_api",
    "navigate",
    "page_snapshot",
    "screenshot",
    "select",
    "select_index",
    "wait_for_selector",
)


async def _take_slot(_arguments: Dict[str, Any]) -> Dict[str, Any]:
    limit, window = browser.MAX_REQUESTS_PER_MINUTE, browser.RATE_LIMIT_WINDOW_SECONDS
    return {RATE_SLOT_KEY: await browser._rate_limiter.acquire_window(browser._RATE_LIMIT_KEY, limit, window)}


for _tool in RATE_LIMITED_TOOLS:
    declare_call_context("browser_mcp", _tool, _take_slot)
