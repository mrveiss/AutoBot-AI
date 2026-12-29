# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23512: web-search output is compact entries, and the cap counts content, not layout padding."""

import re
from unittest.mock import AsyncMock, patch

import pytest

from chat_workflow import tool_handler as handler_module
from chat_workflow.tool_handler import ToolHandlerMixin
from chat_workflow.web_search_results import (
    FALLBACK_FLAG,
    TRUNCATION_MARK,
    WEB_SEARCH_RESULTS_MAX_CHARS,
    cap_entries,
    collapse_whitespace,
    format_search_entries,
    format_text_fallback,
    parse_search_entries,
)

PAD = " " * 40 + "\n\n\n" + " " * 40


def _block(i: int) -> str:
    return (
        f'<div class="result results_links web-result">{PAD}'
        f'<h2 class="result__title">{PAD}'
        f'<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2F{i}&amp;rut=x">'
        f"{PAD}Title {i}{PAD}</a></h2>"
        f'<a class="result__snippet" href="x">{PAD}Snippet   for {i}{PAD}</a></div>'
    )


PAGE = f"<html><body><div class='results'>{''.join(_block(i) for i in range(8))}</div></body></html>"


def test_entries_are_extracted_with_resolved_urls_and_collapsed_text() -> None:
    entries = parse_search_entries(PAGE)
    assert len(entries) == 5
    assert entries[0] == {"title": "Title 0", "url": "https://example.org/0", "snippet": "Snippet for 0"}


@pytest.mark.parametrize(
    "href",
    [
        "javascript:alert(1)",
        "//duckduckgo.com/l/?uddg=javascript%3Aalert(1)",
        "//duckduckgo.com/l/?uddg=data%3Atext%2Fhtml%2Cx",
        "file:///etc/passwd",
        "//duckduckgo.com/l/?uddg=file%3A%2F%2F%2Fetc%2Fpasswd",
        "//duckduckgo.com/l/?uddg=%01https%3A%2F%2Fexample.org",
        "http:no-host",
        "https://:443/path",
        "//duckduckgo.com/l/?uddg=https%3A%2F%2F%3A443%2Fx",
        "https://[invalid",
    ],
)
def test_non_http_links_are_dropped(href: str) -> None:
    page = f'<div class="result"><h2><a href="{href}">T</a></h2></div>'
    assert parse_search_entries(page) == []


def test_a_malformed_link_drops_only_its_own_entry() -> None:
    bad = '<div class="result"><h2><a class="result__a" href="https://[invalid">Bad</a></h2></div>'
    entries = parse_search_entries(f"<html><body>{bad}{_block(1)}</body></html>")
    assert [e["url"] for e in entries] == ["https://example.org/1"]


def test_formatter_collapses_title_and_snippet_from_any_path() -> None:
    text = format_search_entries("q", [{"title": "A\n\n  title", "url": "https://x.org", "snippet": "one\n   two"}])
    assert "1. **A title**\n   https://x.org\n   one two" in text


def test_page_without_result_markup_yields_no_entries() -> None:
    assert parse_search_entries("<html><body><p>nothing</p></body></html>") == []
    assert parse_search_entries("") == []


def test_formatted_entries_hold_no_padding_and_fit_the_cap() -> None:
    text = format_search_entries("q", cap_entries(parse_search_entries(PAGE)))
    assert not re.search(r"\S {2,}", text)  # page padding collapsed; the 3-space entry indent is layout
    assert "1. **Title 0**" in text and "https://example.org/4" in text
    assert len(text) < WEB_SEARCH_RESULTS_MAX_CHARS


def test_cap_counts_content_so_padding_does_not_cost_entries() -> None:
    entries = parse_search_entries(PAGE)
    content = sum(len(e["title"]) + len(e["url"]) + len(e["snippet"]) for e in entries)
    assert len(cap_entries(entries, max_chars=content)) == len(entries)
    assert len(cap_entries(entries, max_chars=content - 1)[-1]["snippet"]) < len(entries[-1]["snippet"])
    tiny = cap_entries(entries, max_chars=1)
    assert len(tiny) == 1 and tiny[0]["snippet"] == "" and tiny[0]["title"] == "Title 0"


def test_text_fallback_is_collapsed_and_flagged() -> None:
    raw = f"first{PAD}second"
    out = format_text_fallback("q", raw)
    assert FALLBACK_FLAG in out
    assert out.endswith("first second")


def test_text_fallback_cap_counts_content_not_padding() -> None:
    words = " ".join(["word"] * 50)
    padded = words.replace(" ", PAD)
    assert TRUNCATION_MARK not in format_text_fallback("q", padded, max_chars=len(words))
    assert TRUNCATION_MARK in format_text_fallback("q", padded, max_chars=len(words) - 1)
    assert collapse_whitespace(padded) == words


def _vm(html: str, text: str = ""):
    async def send(action, params, session_id=None):
        if action == "evaluate":
            return {"result": {"result": {"html": html, "url": "u"}}}
        if action == "get_text":
            return {"result": {"text": text}}
        return {"success": True}

    return AsyncMock(side_effect=send)


@pytest.mark.asyncio
async def test_browser_vm_search_returns_entries_when_the_page_has_them() -> None:
    mixin = ToolHandlerMixin.__new__(ToolHandlerMixin)
    with patch("api.browser_mcp.send_to_browser_vm", _vm(PAGE)):
        out = await mixin._web_search_via_browser_vm("q", "s")
    assert "1. **Title 0**" in out and "https://example.org/0" in out
    assert FALLBACK_FLAG not in out


@pytest.mark.asyncio
async def test_browser_vm_search_flags_the_text_fallback_when_no_entries() -> None:
    mixin = ToolHandlerMixin.__new__(ToolHandlerMixin)
    vm = _vm("<html><body>x</body></html>", text=f"plain{PAD}text")
    with patch("api.browser_mcp.send_to_browser_vm", vm):
        out = await mixin._web_search_via_browser_vm("q", "s")
    assert FALLBACK_FLAG in out and out.endswith("plain text")


@pytest.mark.asyncio
async def test_registry_failure_is_logged_at_warning_naming_the_path() -> None:
    mixin = ToolHandlerMixin.__new__(ToolHandlerMixin)
    with (
        patch("agent_loop.search.registry_search", AsyncMock(side_effect=RuntimeError("boom"))),
        patch.object(handler_module, "logger") as log,
    ):
        assert await mixin._web_search_via_registry("q", 5) == []
    fmt, *args = log.warning.call_args.args
    line = fmt % tuple(args)
    assert "path=registry" in line and "boom" in line and "s)" in line


@pytest.mark.asyncio
async def test_empty_registry_result_is_logged_as_zero_entries() -> None:
    mixin = ToolHandlerMixin.__new__(ToolHandlerMixin)
    with (
        patch("agent_loop.search.registry_search", AsyncMock(return_value=[])),
        patch.object(handler_module, "logger") as log,
    ):
        assert await mixin._web_search_via_registry("q", 5) == []
    fmt, *args = log.info.call_args.args
    assert "path=registry" in fmt % tuple(args) and "0 entries" in fmt % tuple(args)
    log.warning.assert_not_called()


@pytest.mark.asyncio
async def test_playwright_unsuccessful_search_is_logged_with_its_error() -> None:
    mixin = ToolHandlerMixin.__new__(ToolHandlerMixin)
    failed = AsyncMock(return_value={"success": False, "error": "worker timed out"})
    with (
        patch.object(mixin, "_web_search_via_registry", AsyncMock(return_value=[])),
        patch("services.playwright_service.search_web_embedded", failed),
        patch.object(handler_module, "logger") as log,
    ):
        assert await mixin._web_search_structured_entries("q", 5) == []
    fmt, *args = log.warning.call_args.args
    line = fmt % tuple(args)
    assert "path=playwright" in line and "worker timed out" in line


@pytest.mark.asyncio
async def test_browser_vm_failure_is_logged_at_warning_naming_the_path() -> None:
    mixin = ToolHandlerMixin.__new__(ToolHandlerMixin)
    with (
        patch.object(mixin, "_web_search_via_browser_vm", AsyncMock(side_effect=RuntimeError("vm down"))),
        patch.object(handler_module, "logger") as log,
    ):
        await mixin._web_search_final_fallback("q", "s", 2)
    fmt, *args = log.warning.call_args.args
    line = fmt % tuple(args)
    assert "path=browser-vm" in line and "RuntimeError" in line
    assert "vm down" not in line  # the error's own words may hold the search text (#19225)


@pytest.mark.asyncio
async def test_browser_vm_search_honours_the_callers_max_pages() -> None:
    mixin = ToolHandlerMixin.__new__(ToolHandlerMixin)
    with patch("api.browser_mcp.send_to_browser_vm", _vm(PAGE)):
        out = await mixin._web_search_via_browser_vm("q", "s", 2)
    assert "2. **Title 1**" in out and "3. **" not in out


@pytest.mark.asyncio
async def test_tiny_cap_never_yields_a_header_only_block() -> None:
    mixin = ToolHandlerMixin.__new__(ToolHandlerMixin)
    with patch("api.browser_mcp.send_to_browser_vm", _vm(PAGE)), patch.object(handler_module, "cap_entries") as cap:
        cap.return_value = []
        out = await mixin._web_search_via_browser_vm("q", "s")
    cap.assert_called_once()
    assert out == "No search results found for: q"  # an empty capped list falls back, never a header-only block
