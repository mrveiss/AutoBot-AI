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
from autobot_shared.tool_catalogue import BROWSER_RATE_LIMITED_TOOLS
from services.worker_call_context import RATE_SLOT_KEY, declare_call_context


async def _take_slot(_arguments: Dict[str, Any]) -> Dict[str, Any]:
    limit, window = browser.MAX_REQUESTS_PER_MINUTE, browser.RATE_LIMIT_WINDOW_SECONDS
    return {RATE_SLOT_KEY: await browser._rate_limiter.acquire_window(browser._RATE_LIMIT_KEY, limit, window)}


for _tool in BROWSER_RATE_LIMITED_TOOLS:
    declare_call_context("browser_mcp", _tool, _take_slot)
