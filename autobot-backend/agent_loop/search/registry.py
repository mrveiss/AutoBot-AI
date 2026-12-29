# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Web-search provider registry with selection + graceful fallback.

Built on ``autobot_shared.credential_gated_registry.CredentialGatedRegistry``
(#11664), shared with ``llm_shared.provider_registry``: providers self-register,
the registry applies credential-gating (only registers configured providers)
and a fallback chain so an unreachable/erroring provider degrades to the next
one. Both #9022 and #9023 require graceful fallback to the default provider.

Auto-population reads credentials/instance URLs from ``autobot_shared.ssot_config``
(empty/unset = provider disabled).
"""

from __future__ import annotations

import logging
from typing import List, Optional

from agent_loop.search.base import DEFAULT_RESULT_COUNT, SearchResult, WebSearchProvider
from autobot_shared.credential_gated_registry import (
    CredentialGatedRegistry,
    gated_registry_singleton,
)
from services.web_search_privacy import outbound_query, saved_flag

logger = logging.getLogger(__name__)


class SearchProviderRegistry(CredentialGatedRegistry[WebSearchProvider]):
    """Registry of web-search providers with an ordered fallback chain."""

    def __init__(self) -> None:
        """Create an empty registry."""
        super().__init__()
        self._fallback_chain: List[str] = []

    def register(self, provider: WebSearchProvider) -> None:
        """Register a provider and append it to the fallback chain."""
        name = provider.provider_name
        if self._store_entry(name, provider, kind="search provider"):
            self._fallback_chain.append(name)

    def get_provider(self, name: str) -> Optional[WebSearchProvider]:
        """Return a registered provider by name (or None)."""
        return self._get_entry(name)

    def list_providers(self) -> List[str]:
        """Return registered provider names in fallback order."""
        return list(self._fallback_chain)

    def _ordered_candidates(self, preferred: Optional[str]) -> List[WebSearchProvider]:
        """Build the try-order: preferred first, then the fallback chain."""
        order: List[str] = []
        if preferred and preferred in self._providers:
            order.append(preferred)
        for name in self._fallback_chain:
            if name not in order:
                order.append(name)
        return [self._providers[name] for name in order]

    async def search(
        self,
        query: str,
        *,
        provider: Optional[str] = None,
        category: Optional[str] = None,
        count: int = DEFAULT_RESULT_COUNT,
    ) -> List[SearchResult]:
        """Search via the selected provider, falling back on error.

        Returns ``[]`` when no provider is configured or all candidates fail.
        A provider that returns ``[]`` (reachable, zero hits) is accepted as-is.
        With ``anonymize_requests`` on, providers get the masked query (#19225);
        a query that may not be sent raises ``QueryBlocked``. With ``filter_adult_content`` on,
        a provider that cannot filter gets no query.
        """
        query = outbound_query(query)
        filtering = saved_flag("filter_adult_content")
        candidates = self._ordered_candidates(provider)
        if not candidates:
            logger.debug("No web-search provider configured; returning no results")
            return []

        last_error: Optional[Exception] = None
        for candidate in candidates:
            if filtering and not candidate.filters_adult_content:
                logger.info("Search provider %s skipped: it cannot filter adult content", candidate.provider_name)
                continue
            if not await candidate.is_available():
                continue
            try:
                return await candidate.search(query, category=category, count=count)
            except Exception as exc:  # graceful fallback to the next provider
                last_error = exc
                logger.warning(
                    "Search provider %s failed (%s); trying fallback",
                    candidate.provider_name,
                    type(exc).__name__,
                )
        if last_error:
            logger.error("All web-search providers failed; last error: %s", type(last_error).__name__)
        return []


def _populate_default_providers(registry: SearchProviderRegistry) -> None:
    """Register credential-gated providers from ssot_config (#9022/#9023)."""
    # Import lazily so optional config/deps never break startup-import-smoke.
    from agent_loop.search.brave_provider import BraveSearchProvider
    from agent_loop.search.searxng_provider import SYSTEM_ENDPOINT_KEY, SearXNGSearchProvider
    from autobot_shared.ssot_config import config
    from services.provider_key_vault import registration_refusal, resolve_provider_key

    # Credentials/URL resolve through the vault seam (vault first; env as a
    # logged fallback, #15267, #18094) -- the same treatment llm_shared.provider_registry
    # already gives its seven LLM provider keys.
    # A vault refusal of any one SearXNG credential skips SearXNG whole (never a half-authenticated
    # provider) with the reason logged; Brave is contained separately (#18094).
    with registration_refusal("SearXNG search provider"):
        searxng_url = resolve_provider_key("SEARXNG_INSTANCE_URL", getattr(config, "searxng_instance_url", ""))
        if searxng_url:
            registry.register(
                SearXNGSearchProvider(
                    settings={
                        "instance_url": searxng_url,
                        SYSTEM_ENDPOINT_KEY: True,
                        "basic_auth_user": resolve_provider_key(
                            "SEARXNG_BASIC_AUTH_USER", getattr(config, "searxng_basic_auth_user", "")
                        ),
                        "basic_auth_pass": resolve_provider_key(
                            "SEARXNG_BASIC_AUTH_PASS", getattr(config, "searxng_basic_auth_pass", "")
                        ),
                        "token": resolve_provider_key("SEARXNG_TOKEN", getattr(config, "searxng_token", "")),
                    }
                )
            )
        else:
            logger.debug("SEARXNG_INSTANCE_URL not set — SearXNG search provider not registered")

    with registration_refusal("Brave search provider"):
        brave_key = resolve_provider_key("BRAVE_SEARCH_API_KEY", getattr(config, "brave_search_api_key", ""))
        if brave_key:
            registry.register(BraveSearchProvider(settings={"api_key": brave_key}))
        else:
            logger.debug("BRAVE_SEARCH_API_KEY not set — Brave search provider not registered")

    _populate_config_declared_sources(registry)

    from agent_loop.search.content_reach_provider import ContentReachSearchProvider

    registry.register(ContentReachSearchProvider())
    logger.debug("Registered content_reach as fallback web-search provider")


def _populate_config_declared_sources(registry: SearchProviderRegistry) -> None:
    """Register data-driven sources declared in config/research_sources.yaml (#12625, design §4.7).

    Extends this canonical registry rather than a parallel one: each declared
    source becomes an ordinary ``WebSearchProvider`` registration, so it
    shares the exact same credential-gating-free registration path, fallback
    chain, and ``services.research.router`` topic-preference lookup as every
    other provider. An empty/missing config file registers nothing (never
    blocks startup).
    """
    from agent_loop.search.config_declared_provider import ConfigDeclaredSearchProvider, load_source_definitions

    for definition in load_source_definitions():
        registry.register(ConfigDeclaredSearchProvider(definition))
        logger.debug("Registered config-declared search source %r (category=%s)", definition.name, definition.category)


def _warn_if_topic_search_degraded(registry: SearchProviderRegistry) -> None:
    """Log ONE startup warning when no configured search provider is registered (#11665).

    ``is_available`` is async, so probe cheaply and synchronously instead:
    content_reach is the always-registered keyless fallback — when it is the
    only provider (or registration failed entirely), topic search runs in
    best-effort degraded mode. Never blocks startup.
    """
    configured = [name for name in registry.list_providers() if name != "content_reach"]
    if not configured:
        logger.warning(
            "No configured web-search provider registered — topic search is degraded to the "
            "keyless content_reach fallback; set SEARXNG_INSTANCE_URL or BRAVE_SEARCH_API_KEY "
            "to enable reliable topic search"
        )


# Process-wide registry accessor: populates lazily on first use; population
# failures are logged, never raised (see gated_registry_singleton, #11664).
get_search_registry = gated_registry_singleton(
    SearchProviderRegistry,
    _populate_default_providers,
    log=logger,
    post_populate=_warn_if_topic_search_degraded,
)


async def search(
    query: str,
    *,
    provider: Optional[str] = None,
    category: Optional[str] = None,
    count: int = DEFAULT_RESULT_COUNT,
) -> List[SearchResult]:
    """Module-level convenience: search via the default registry."""
    return await get_search_registry().search(query, provider=provider, category=category, count=count)
