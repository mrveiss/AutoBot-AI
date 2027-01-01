# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the saved web research settings do to one research run (#19225).

``services/web_research_config.py`` is where the settings are kept; this module applies the
ones that shape a run. ``WebResearcher.search_web``, which every research method goes
through, calls it, so no caller repeats a check.

Nothing is saved to the knowledge base today: saving needs a signed-in requester's write
scope, and no production path runs the researcher inside one. It starts when a person's
research uses this route.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List
from urllib.parse import urlencode

from autobot_shared.auth.permissions import Permission, role_has_permission
from autobot_shared.env_utils import parse_int_or_default
from autobot_shared.logging_manager import get_logger
from autobot_shared.network_constants import NetworkConstants
from autobot_shared.rate_limiter import RateLimiter
from knowledge.write_scope import CallerWrite, add_document_as, current_caller_write
from services.web_research_config import DEFAULTS
from services.web_search_privacy import BLOCKED_MESSAGE, QueryBlocked, outbound_query, safe_search_params

logger = get_logger(__name__)

#: Stored keys whose change makes a cached answer wrong.
RESULT_SHAPING_KEYS = ("enabled", "min_result_quality", "filter_adult_content", "anonymize_requests")

_SECONDS_PER_DAY = 86400
# One count for all workers, in the shared limiter. Like the researcher's per-minute limit it
# fails open: with Redis down the daily limit is not enforced, and the limiter logs a warning.
_daily_limiter = RateLimiter(scope_prefix="web_research_daily", log_label="web research daily limit")

_ENGINE_ADDRESS = {
    "duckduckgo": NetworkConstants.DUCKDUCKGO_SEARCH_BASE_URL,
    "bing": NetworkConstants.BING_SEARCH_BASE_URL,
    "google": NetworkConstants.GOOGLE_SEARCH_BASE_URL,
}
# The rating labels a page puts on itself in <meta name="rating"> (the second is the RTA label).
_ADULT_RATINGS = frozenset({"adult", "rta-5042-1996-1400-1577-rta"})


def search_url(engine: str, query: str, filter_adult: bool) -> str:
    """The results page of *engine* for *query*, with safe search on or off."""
    return f"{_ENGINE_ADDRESS[engine]}?{urlencode({'q': query, **safe_search_params(engine, filter_adult)})}"


async def page_is_labelled_adult(page: Any) -> bool:
    """True when the loaded page rates itself as adult content."""
    for tag in await page.query_selector_all('meta[name="rating" i]'):
        if (await tag.get_attribute("content") or "").strip().lower() in _ADULT_RATINGS:
            return True
    return False


def _refusal(status: str, message: str, query: str) -> Dict[str, Any]:
    return {
        "status": status,
        "message": message,
        "query": query,
        "results": [],
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
    }


async def admit_search(
    query: str, enabled: bool, config: Dict[str, Any], counted: bool = True
) -> tuple[str, Dict[str, Any] | None]:
    """``(query to send, None)``, or ``("", refusal)`` when this run may not go out.

    A run that is not *counted* (the connection test) takes nothing off the daily limit.
    """
    if not enabled:
        return "", _refusal("disabled", "Web research is disabled. Enable it in settings.", query)
    try:
        outbound = outbound_query(query, config.get("anonymize_requests", DEFAULTS["anonymize_requests"]))
    except QueryBlocked:
        return "", _refusal("blocked_query", BLOCKED_MESSAGE, query)
    limit = max(1, parse_int_or_default("daily_limit", config.get("daily_research_limit"), DEFAULTS["daily_limit"]))
    if counted and not await _daily_limiter.acquire_window("all", max_requests=limit, window_seconds=_SECONDS_PER_DAY):
        message = f"The daily web research limit of {limit} searches is used up. Try again later."
        return "", _refusal("daily_limit_reached", message, query)
    return outbound, None


async def store_results(results: List[Dict[str, Any]]) -> int:
    """Save result pages for the person who asked, as entries only they read; returns how many were saved.

    The same right as POST /knowledge/scrape with ``ingest``: ``knowledge.write``. The person is
    the one of the enclosing ``caller_write_scope``; with none, or without the right, nothing is
    saved.
    """
    caller = current_caller_write()
    if not (caller and caller.user_id and role_has_permission(caller.role, Permission.KNOWLEDGE_WRITE.value)):
        logger.info("Web research results not saved: no requester who may write to the knowledge base")
        return 0
    from knowledge_base_factory import get_knowledge_base_or_none  # lazy: loads the vector stack

    kb = await get_knowledge_base_or_none()
    if kb is None:
        logger.warning("Web research results not saved: the knowledge base is not available")
        return 0
    stored = 0
    for result in results:
        stored += await _store_page(kb, caller, result)
    return stored


async def _store_page(kb: Any, caller: CallerWrite, result: Dict[str, Any]) -> bool:
    """Store one page as *caller*'s private entry, when the web content check lets it through."""
    from web_fetch.ingest import storable_page_text  # lazy: loads the content firewall

    url, title = result.get("url", ""), result.get("title", "")
    try:
        content = await storable_page_text(result.get("content", ""), url, title)
        if content is None:
            return False
        user = {"user_id": caller.user_id, "org_id": caller.org_id, "role": caller.role}
        # An admin's scope stamps nothing, so owner and visibility are named here for every role.
        metadata = {"title": title, "url": url, "owner_id": caller.user_id, "visibility": "private"}
        if caller.org_id:
            metadata["organization_id"] = caller.org_id
        answer = await add_document_as(kb, user, content=content, metadata=metadata, source="web_research")
    except Exception as exc:  # the research answer is returned whether or not a page could be saved
        logger.warning("Web research result not saved: %s", type(exc).__name__)
        return False
    return answer.get("status") == "success"
