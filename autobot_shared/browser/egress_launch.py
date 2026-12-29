# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How a browser launched from Python is put behind the egress proxy (#16562).

Every Python ``chromium.launch`` takes its options from :func:`guarded_launch_options`; an attached browser is
used only if :func:`is_guarded_browser` says it is behind the proxy. The browser worker's JavaScript carries the
same flag list (``egress-guard.js``); a test keeps the two equal.
"""

from __future__ import annotations

import asyncio

from autobot_shared.browser.egress_proxy import GUARD_HEADER, EgressProxy
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: Ways around an HTTP proxy, closed: QUIC and WebRTC UDP, and name lookups made by the browser itself.
BROWSER_GUARD_ARGS = (
    "--disable-quic",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--dns-prefetch-disable",
    "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1",
)
#: Chromium sends loopback addresses around a proxy unless this rule removes the implicit bypass.
PROXY_BYPASS = "<-loopback>"

#: A reserved name that can never resolve (RFC 2606), so it is a sentinel and not a setting: a guarded browser
#: gets the proxy's refusal for it, any other browser a DNS error.
_PROBE_HOST = "egress-guard-check.invalid"
_PROBE_TIMEOUT_MS = 5000

_proxies: dict[asyncio.AbstractEventLoop, EgressProxy] = {}


class EgressRefused(RuntimeError):
    """A navigation the proxy answered itself: there is no page from the site to read."""

    def __init__(self, verdict: str) -> None:
        super().__init__(f"browser egress guard: {verdict}")
        self.refused = verdict == "refused"

    def failure(self) -> dict:
        """The navigation result to return; ``blocked_by_guard`` marks an address the rules refuse."""
        error = "refused or unreachable through the browser egress guard"
        return {"success": False, "error": error, "blocked_by_guard": self.refused}


async def guarded_goto(page, url: str, **options):
    """``page.goto`` that raises :class:`EgressRefused` when the final response is the proxy's own."""
    response = await page.goto(url, **options)
    if response is not None and GUARD_HEADER in response.headers:
        raise EgressRefused(response.headers[GUARD_HEADER])
    return response


async def _shared_proxy() -> EgressProxy:
    """This event loop's public-only proxy, started on first use."""
    loop = asyncio.get_running_loop()
    proxy = _proxies.get(loop)
    if proxy is None:
        for stale in [known for known in _proxies if known.is_closed()]:
            del _proxies[stale]
        proxy = EgressProxy()
        await proxy.start()
        _proxies[loop] = proxy
    return proxy


async def guarded_launch_options(args: list[str], **options) -> dict:
    """*options* plus ``args`` and ``proxy`` for ``chromium.launch``; raises rather than launch without the proxy."""
    proxy = await _shared_proxy()
    return {
        **options,
        "args": [*args, *BROWSER_GUARD_ARGS],
        "proxy": {"server": proxy.url, "bypass": PROXY_BYPASS},
    }


async def is_guarded_browser(browser) -> bool:
    """True only if a new context of this attached *browser* connects through an egress proxy."""
    try:
        context = await browser.new_context()
        try:
            page = await context.new_page()
            response = await page.goto(f"http://{_PROBE_HOST}/", timeout=_PROBE_TIMEOUT_MS)
            return response is not None and response.headers.get(GUARD_HEADER) == "refused"
        finally:
            await context.close()
    except Exception:
        logger.debug("attached browser did not answer the egress check", exc_info=True)
        return False
