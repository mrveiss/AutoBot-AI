# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Compact web-search output for ``chat_workflow.tool_handler`` (#23512).

The browser-VM last resort used to hand the model the raw ``textContent`` of the
results page, cut at a fixed length: mostly layout whitespace, so the real results
past the cut were lost. This module extracts result entries (title, URL, snippet)
from the page HTML, collapses whitespace before any cap is applied (the cap counts
content, not padding), and formats entries for every search path.
"""

import html as html_lib
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from bs4 import BeautifulSoup

from async_chat_workflow import WorkflowMessage
from autobot_shared.env_utils import env_int
from autobot_shared.network_constants import NetworkConstants
from services.web_search_privacy import BLOCKED_MESSAGE, QueryBlocked, outbound_query, safe_search_params
from web_search_schema import WEB_SEARCH_MAX_RESULTS  # noqa: F401 -- the one home (#23512); re-exported here

# Cap on the content of one search result block sent to the model (and shown in the chat).
WEB_SEARCH_RESULTS_MAX_CHARS: int = env_int("AUTOBOT_WEB_SEARCH_RESULTS_MAX_CHARS", default=3000)

# Selectors mirror autobot-browser-worker/search-snippet.js and playwright-server.js (one markup, two readers).
_RESULT_SELECTORS = ('[data-testid="result"]', ".result")
_TITLE_SELECTOR = "h2 a, h3 a, .result__title a"
_SNIPPET_SELECTORS = ('[data-result="snippet"]', '[data-testid="result-snippet"]', ".result__snippet")
_REDIRECT_PARAM = "uddg"
_ALLOWED_SCHEMES = ("http", "https")
FALLBACK_FLAG = "[page text fallback: no result entries could be extracted]"
TRUNCATION_MARK = "... [results truncated]"


def collapse_whitespace(text: str) -> str:
    """Collapse every whitespace run to one space and trim the ends."""
    return " ".join((text or "").split())


def _real_url(href: str) -> str:
    """Resolve a search-engine redirect link to its target; only http(s) survives, anything else is ""."""
    try:
        target = parse_qs(urlparse(href).query).get(_REDIRECT_PARAM)
        url = target[0] if target else (f"https:{href}" if href.startswith("//") else href)
        parts = urlparse(url)
        host = parts.hostname
    except ValueError:  # a malformed link (e.g. "https://[x") drops this entry, never the whole result list
        return ""
    # A printable URL with an http(s) scheme and a real hostname; control characters never reach the model.
    return url if url.isprintable() and parts.scheme in _ALLOWED_SCHEMES and host else ""


def _snippet_of(block: Any) -> str:
    for selector in _SNIPPET_SELECTORS:
        node = block.select_one(selector)
        text = collapse_whitespace(node.get_text(" ")) if node else ""
        if text:
            return text
    return ""


def _entry_of(block: Any) -> dict[str, str] | None:
    link = block.select_one(_TITLE_SELECTOR)
    title = collapse_whitespace(link.get_text(" ")) if link else ""
    href = (link.get("href") or "").strip() if link else ""
    url = _real_url(html_lib.unescape(href)) if href else ""
    if not (title and url):
        return None
    return {"title": title, "url": url, "snippet": _snippet_of(block)}


def parse_search_entries(page_html: str, max_results: int = WEB_SEARCH_MAX_RESULTS) -> list[dict[str, str]]:
    """Result entries ``{title, url, snippet}`` from a results page, [] when the markup has none."""
    soup = BeautifulSoup(page_html or "", "html.parser")
    for selector in _RESULT_SELECTORS:
        entries = [e for e in map(_entry_of, soup.select(selector)) if e]
        if entries:
            return entries[:max_results]
    return []


def cap_entries(entries: list[dict[str, str]], max_chars: int = WEB_SEARCH_RESULTS_MAX_CHARS) -> list[dict[str, str]]:
    """Keep entries while their content fits ``max_chars``; the first entry is always kept, its snippet cut to fit.

    The cap counts content (title, URL, snippet), not the numbering or markup the formatter adds.
    """
    kept: list[dict[str, str]] = []
    used = 0
    for entry in entries:
        fixed = len(entry["title"]) + len(entry["url"])
        room = max(max_chars - used - fixed, 0)
        if kept and max_chars - used - fixed < 0:
            break
        kept.append({**entry, "snippet": entry["snippet"][:room]})
        used += fixed + len(kept[-1]["snippet"])
    return kept


def format_search_entries(query: str, entries: list[dict], max_results: int = WEB_SEARCH_MAX_RESULTS) -> str:
    """The numbered result list every search path hands the model."""
    lines = [f'Web search results for "{query}":\n']
    for i, entry in enumerate(entries[:max_results], 1):
        title = collapse_whitespace(entry.get("title", "")) or "No title"
        snippet = collapse_whitespace(entry.get("snippet", entry.get("description", "")))
        lines.append(f"{i}. **{title}**\n   {entry.get('url', '')}\n   {snippet}\n")
    return "\n".join(lines)


def vm_search_url(query: str) -> str:
    """The browser-VM results page, with the saved privacy settings applied (#19225)."""
    params = {"q": outbound_query(query), **safe_search_params("duckduckgo")}
    return f"{NetworkConstants.DUCKDUCKGO_HTML_SEARCH_URL}?{urlencode(params)}"


def blocked_search(query: str, execution_results: list[dict[str, Any]]) -> WorkflowMessage | None:
    """The message for a search whose query may not be sent, else None; records the refusal."""
    try:
        outbound_query(query)
    except QueryBlocked:
        execution_results.append({"tool": "web_search", "status": "error", "error": BLOCKED_MESSAGE})
        return WorkflowMessage(
            type="error",
            content=BLOCKED_MESSAGE,
            metadata={"tool": "web_search", "error": True, "reason": "query_blocked"},
        )
    return None


def format_text_fallback(query: str, raw_text: str, max_chars: int = WEB_SEARCH_RESULTS_MAX_CHARS) -> str:
    """Whitespace-collapsed page text, flagged as a fallback; the cap counts content only."""
    text = collapse_whitespace(raw_text)
    clipped = text[:max_chars] + (f" {TRUNCATION_MARK}" if len(text) > max_chars else "")
    return f'Web search results for "{query}":\n\n{FALLBACK_FLAG}\n{clipped}'


async def page_text_fallback(query: str, vm_session_id: str) -> str:
    """Flagged, whitespace-collapsed page text when the results markup yielded no entries."""
    from api.browser_mcp import send_to_browser_vm  # lazy: circular import

    for selector in ("div.results", "body"):
        reply = await send_to_browser_vm("get_text", {"selector": selector}, session_id=vm_session_id)
        raw_text = reply.get("result", reply).get("text", "")
        if collapse_whitespace(raw_text):
            return format_text_fallback(query, raw_text)
    return f"No search results found for: {query}"
