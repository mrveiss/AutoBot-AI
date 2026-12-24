# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Both snapshot endpoints report a failed accessibility capture as a failure (#23711)."""

from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest
from fastapi import HTTPException
from playwright.async_api import Page

from api import browser_mcp
from api import playwright as playwright_api
from api.schemas_code import SnapshotWithRegionsRequest
from api.schemas_system import BrowserPageSnapshotRequest


def _manager_with_broken_capture():
    page = create_autospec(Page, instance=True)
    page.aria_snapshot.side_effect = RuntimeError("detached")
    page.screenshot.return_value = b"png"
    page.evaluate.return_value = []
    page.viewport_size = {"width": 800, "height": 600}
    manager = MagicMock()
    manager.get_session.return_value = MagicMock(page=page)
    return manager


@pytest.mark.asyncio
async def test_page_snapshot_answers_503(monkeypatch):
    monkeypatch.setattr(browser_mcp, "get_research_browser_manager", _manager_with_broken_capture)
    monkeypatch.setattr(browser_mcp._rate_limiter, "acquire_window", AsyncMock(return_value=True))

    with pytest.raises(HTTPException) as raised:
        await browser_mcp.page_snapshot_mcp(BrowserPageSnapshotRequest(session_id="s"))

    assert raised.value.status_code == 503


@pytest.mark.asyncio
async def test_snapshot_with_regions_keeps_regions_and_says_the_tree_is_missing(monkeypatch):
    monkeypatch.setattr(playwright_api, "get_research_browser_manager", _manager_with_broken_capture)

    response = await playwright_api.snapshot_with_regions(SnapshotWithRegionsRequest(session_id="s"))

    assert response.success is False
    assert response.message == "Accessibility tree unavailable"
    assert response.data.screenshot
    assert response.data.accessibility_text == ""
