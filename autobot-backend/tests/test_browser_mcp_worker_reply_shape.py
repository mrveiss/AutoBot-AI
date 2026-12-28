# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Capture endpoints read the payload the worker nests under ``result`` (#22142).

The worker answers ``{"success", "action", "result": {"image": ...}}``. The routes read the
top level, so ``base64_image`` was always ``None`` and the SLM Browser never showed a page.
"""

from unittest.mock import AsyncMock, patch

import pytest

from api import browser_mcp
from api.schemas_system import BrowserGetAttributeRequest, BrowserGetTextRequest, BrowserScreenshotRequest


def _reply(payload):
    return {"success": True, "action": "x", "result": payload, "session_id": "s"}


@pytest.fixture(autouse=True)
def _no_rate_limit():
    with patch.object(browser_mcp._rate_limiter, "acquire_window", AsyncMock(return_value=True)):
        yield


@pytest.mark.asyncio
async def test_screenshot_returns_the_nested_image():
    with patch.object(browser_mcp, "send_to_browser_vm", AsyncMock(return_value=_reply({"image": "QUJD"}))):
        out = await browser_mcp.screenshot_mcp(BrowserScreenshotRequest())
    assert out["base64_image"] == "QUJD"


@pytest.mark.asyncio
async def test_screenshot_without_a_payload_is_none_not_an_error():
    with patch.object(browser_mcp, "send_to_browser_vm", AsyncMock(return_value={"success": True})):
        out = await browser_mcp.screenshot_mcp(BrowserScreenshotRequest())
    assert out["base64_image"] is None


@pytest.mark.asyncio
async def test_get_text_and_get_attribute_return_nested_payload():
    with patch.object(browser_mcp, "send_to_browser_vm", AsyncMock(return_value=_reply({"text": "hi"}))):
        text = await browser_mcp.get_text_mcp(BrowserGetTextRequest(selector="h1"))
    with patch.object(browser_mcp, "send_to_browser_vm", AsyncMock(return_value=_reply({"value": "v"}))):
        attr = await browser_mcp.get_attribute_mcp(BrowserGetAttributeRequest(selector="a", attribute="href"))
    assert text["text"] == "hi"
    assert attr["value"] == "v"


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [{"success": True}, {"success": True, "result": "oops"}, {"result": ["x"]}])
async def test_get_text_and_get_attribute_survive_a_missing_or_non_dict_result(reply):
    with patch.object(browser_mcp, "send_to_browser_vm", AsyncMock(return_value=reply)):
        text = await browser_mcp.get_text_mcp(BrowserGetTextRequest(selector="h1"))
        attr = await browser_mcp.get_attribute_mcp(BrowserGetAttributeRequest(selector="a", attribute="href"))
    assert text["text"] is None
    assert attr["value"] is None
