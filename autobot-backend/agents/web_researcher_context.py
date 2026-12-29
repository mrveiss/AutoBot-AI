# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The browser contexts of the web researcher: one it keeps, and one per anonymized search (#19225).

A context holds its own cookies. A search with a context of its own neither meets the cookies of
an earlier search nor loses its own, such as a solved CAPTCHA, to one that starts meanwhile.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, AsyncIterator, Dict

if TYPE_CHECKING:
    from playwright.async_api import Browser, BrowserContext, Page

_STEALTH_SCRIPT = """
    Object.defineProperty(navigator, 'webdriver', {
        get: () => undefined,
    });
    Object.defineProperty(navigator, 'plugins', {
        get: () => [1, 2, 3, 4, 5],
    });
    Object.defineProperty(navigator, 'languages', {
        get: () => ['en-US', 'en'],
    });
    const originalQuery = window.navigator.permissions.query;
    window.navigator.permissions.query = (parameters) => (
        parameters.name === 'notifications' ?
        Promise.resolve({ state: Notification.permission }) :
        originalQuery(parameters)
    );
"""

#: The context of the search running in this task; None means the kept one.
_own_context: ContextVar[BrowserContext | None] = ContextVar("web_search_own_context", default=None)


async def create_context(browser: Browser, fingerprint: Dict[str, Any]) -> BrowserContext:
    """Create a browser context with anti-detection."""
    context = await browser.new_context(
        user_agent=fingerprint["user_agent"],
        viewport=fingerprint["viewport"],
        timezone_id=fingerprint["timezone"],
        locale=fingerprint["language"].split(",")[0],
        extra_http_headers={
            "Accept-Language": fingerprint["language"],
            "Accept-Encoding": "gzip, deflate, br",
            "Accept": ("text/html,application/xhtml+xml," "application/xml;q=0.9,image/webp,*/*;q=0.8"),
            "DNT": "1",
            "Connection": "keep-alive",
            "Upgrade-Insecure-Requests": "1",
        },
    )
    try:
        await context.add_init_script(_STEALTH_SCRIPT)
    except BaseException:
        await context.close()
        raise
    return context


@asynccontextmanager
async def own_context(browser: Browser, fingerprint: Dict[str, Any]) -> AsyncIterator[None]:
    """Give the search in this block a context of its own, closed at the end with its cookies."""
    context = await create_context(browser, fingerprint)
    token = _own_context.set(context)
    try:
        yield
    finally:
        _own_context.reset(token)
        await context.close()


async def open_page(kept: BrowserContext | None) -> Page:
    """A page in this search's own context, or in the *kept* one."""
    context = _own_context.get() or kept
    if context is None:
        raise RuntimeError("the browser is not started")
    return await context.new_page()
