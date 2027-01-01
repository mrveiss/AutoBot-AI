# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""SearXNG self-hosted meta-search provider (#9022).

Privacy-preserving search: queries a user-run SearXNG instance via its JSON
API. No API key required — only the instance URL. Supports instances behind
HTTP Basic auth or a bearer/token header, and per-search engine categories
(general / news / code / academic). Credential-gated: empty URL = disabled.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import aiohttp

from agent_loop.search.base import (
    CATEGORY_ACADEMIC,
    CATEGORY_CODE,
    CATEGORY_GENERAL,
    CATEGORY_NEWS,
    DEFAULT_RESULT_COUNT,
    SearchResult,
    WebSearchProvider,
)
from autobot_shared.http_client import get_http_client
from services.vault_bound_key import resolve_vault_bound
from services.web_search_privacy import safe_search_params

logger = logging.getLogger(__name__)

# Map normalized categories onto SearXNG ``categories`` query values.
_CATEGORY_MAP = {
    CATEGORY_GENERAL: "general",
    CATEGORY_NEWS: "news",
    CATEGORY_CODE: "it",
    CATEGORY_ACADEMIC: "science",
}

_REQUEST_TIMEOUT_S = 15

#: Settings flag the registry sets on the provider built for the configured system endpoint.
SYSTEM_ENDPOINT_KEY = "system_endpoint"


class SearXNGSearchProvider(WebSearchProvider):
    """Search backend backed by a self-hosted SearXNG instance."""

    provider_name = "searxng"
    filters_adult_content = True

    def __init__(self, settings: Optional[Dict[str, Any]] = None) -> None:
        """Init from settings: ``instance_url`` (required), optional auth.

        ``system_endpoint`` marks the instance as the configured system one: only then are the
        credentials re-resolved from the vault on every read (#22628). For a caller-supplied
        instance the caller's auth is used exactly as given, and absent stays absent.
        """
        super().__init__(settings)
        self.instance_url: str = str(self._get_setting("instance_url", "")).rstrip("/")
        self._system_endpoint = bool(self._get_setting(SYSTEM_ENDPOINT_KEY, False))
        self._explicit = {
            name: str(self._get_setting(name, "")) for name in ("basic_auth_user", "basic_auth_pass", "token")
        }

    def _credential(self, name: str, env_var: str, config_attr: str) -> str:
        """The caller's value, or for the system endpoint the vault's current value over it."""
        explicit = self._explicit[name]
        if not self._is_system_endpoint():
            return explicit
        return resolve_vault_bound(env_var, config_attr, explicit, explicit_wins=False)

    def _is_system_endpoint(self) -> bool:
        """Flagged AND still the configured system URL (re-read each time, as the registry resolves it).

        A vault refusal reads as "not the system endpoint": the vault credentials are never sent on doubt.
        """
        if not (self._system_endpoint and self.instance_url):
            return False
        system_url = resolve_vault_bound("SEARXNG_INSTANCE_URL", "searxng_instance_url", explicit_wins=False)
        return system_url.rstrip("/") == self.instance_url

    @property
    def basic_auth_user(self) -> str:
        return self._credential("basic_auth_user", "SEARXNG_BASIC_AUTH_USER", "searxng_basic_auth_user")

    @property
    def basic_auth_pass(self) -> str:
        return self._credential("basic_auth_pass", "SEARXNG_BASIC_AUTH_PASS", "searxng_basic_auth_pass")

    @property
    def token(self) -> str:
        return self._credential("token", "SEARXNG_TOKEN", "searxng_token")

    async def is_available(self) -> bool:
        """Available when an instance URL is configured."""
        return bool(self.instance_url)

    def _build_headers(self) -> Dict[str, str]:
        """The Authorization header: a bearer token or HTTP Basic, whichever is configured."""
        token, user = self.token, self.basic_auth_user
        if token and user:
            raise ValueError("SearXNG: configure a token or basic auth, not both")
        if token:
            return {"Authorization": f"Bearer {token}"}
        if user:
            basic = aiohttp.encode_basic_auth(user, self.basic_auth_pass, encoding="latin1")
            return {"Authorization": basic}
        return {}

    def _build_params(self, query: str, category: Optional[str]) -> Dict[str, str]:
        """Assemble the SearXNG JSON-API query parameters."""
        params = {"q": query, "format": "json", **safe_search_params("searxng")}
        mapped = _CATEGORY_MAP.get(category or CATEGORY_GENERAL)
        if mapped:
            params["categories"] = mapped
        return params

    async def search(
        self,
        query: str,
        *,
        category: Optional[str] = None,
        count: int = DEFAULT_RESULT_COUNT,
    ) -> List[SearchResult]:
        """Query the SearXNG instance; raise on unreachable for fallback."""
        if not self.instance_url:
            raise RuntimeError("SearXNG instance_url not configured")

        url = f"{self.instance_url}/search"
        timeout = aiohttp.ClientTimeout(total=_REQUEST_TIMEOUT_S)
        client = get_http_client()
        async with await client.get(
            url,
            params=self._build_params(query, category),
            headers=self._build_headers(),
            timeout=timeout,
        ) as resp:
            if resp.status != 200:
                body = await resp.text()
                raise RuntimeError(f"SearXNG HTTP {resp.status}: {body[:200]}")
            data = await resp.json()

        return self._normalize(data, count)

    @staticmethod
    def _normalize(data: Dict[str, Any], count: int) -> List[SearchResult]:
        """Turn the SearXNG JSON payload into normalized results."""
        results: List[SearchResult] = []
        for item in data.get("results", [])[:count]:
            results.append(
                SearchResult(
                    title=item.get("title", "") or "",
                    url=item.get("url", "") or "",
                    snippet=item.get("content", "") or "",
                    freshness=item.get("publishedDate"),
                    source=item.get("engine"),
                )
            )
        return results
