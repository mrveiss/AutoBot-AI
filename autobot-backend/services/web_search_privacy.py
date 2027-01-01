# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``anonymize_requests`` and ``filter_adult_content`` for every web search (#19225).

The one place a search asks what may leave and how strict the engine's safe search is:
the provider registry, the content_reach web search, the Playwright search service, the
chat browser fallback and the web researcher.
"""

from autobot_shared.logging_manager import get_logger
from services.web_research_config import load_settings

logger = get_logger(__name__)

BLOCKED_MESSAGE = (
    "The search query was not sent: it is too long, or holds sensitive data such as a key, "
    "a card number or only personal details."
)

#: A longer query is not sent. It also keeps the pattern scan short enough for the event loop.
_MAX_QUERY_CHARS = 2000

# Each engine's or provider's own safe-search parameter: (name, when filtering, when not).
_SAFE_SEARCH = {
    "duckduckgo": ("kp", "1", "-2"),
    "bing": ("adlt", "strict", "off"),
    "google": ("safe", "active", "off"),
    "searxng": ("safesearch", "2", "0"),
    "brave": ("safesearch", "strict", "off"),
    "reddit": ("include_over_18", "off", "on"),
    "ddgs": ("safesearch", "on", "off"),
}


class QueryBlocked(Exception):
    """The query holds data that is never sent, or nothing is left of it after masking."""


def saved_flag(field: str) -> bool:
    """A saved on/off research setting; on (the careful side) when the settings cannot be read."""
    try:
        from config import config_manager

        return bool(load_settings(config_manager)[field])
    except Exception as exc:
        logger.warning("Web research setting %s unreadable, treating as on: %s", field, type(exc).__name__)
        return True


def outbound_query(query: str, anonymize: bool | None = None) -> str:
    """The form of *query* that may be sent; *anonymize* None means the saved setting.

    With it on, the search policy of the outbound PII pipeline drops personal details, and a
    query holding a key or card number, or nothing else to search for, raises :class:`QueryBlocked`.
    """
    if len(query) > _MAX_QUERY_CHARS:
        raise QueryBlocked(BLOCKED_MESSAGE)
    if not query.strip() or not (saved_flag("anonymize_requests") if anonymize is None else anonymize):
        return query
    from a2a.pii_pipeline import PIIBlocked, scrub_search_query  # lazy: a2a/__init__ loads its task runtime

    try:
        outbound = scrub_search_query(query)
    except PIIBlocked:
        raise QueryBlocked(BLOCKED_MESSAGE) from None
    if not any(c.isalnum() for c in outbound):
        raise QueryBlocked(BLOCKED_MESSAGE)
    return outbound


def safe_search_params(engine: str, filtering: bool | None = None) -> dict[str, str]:
    """*engine*'s safe-search parameter; *filtering* None means the saved setting."""
    name, on, off = _SAFE_SEARCH[engine]
    if filtering is None:
        filtering = saved_flag("filter_adult_content")
    return {name: on if filtering else off}
