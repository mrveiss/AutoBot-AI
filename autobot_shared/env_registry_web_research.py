# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Env vars for the third-party reader / search fast paths (autobot_shared/ssot_third_party_reach.py, #21850).

A sibling of ``env_registry_agent_tools.py``, which imports it. The reader and search services receive every
URL and query a fast path sends them, so the switch defaults to off and the base URLs are the only place the
destinations are named.
"""

from __future__ import annotations

from autobot_shared.env_registry import EnvVarSpec, register_env_var

#: One home for the two destinations: ``ssot_third_party_reach.py`` reads them back from here, so the
#: registry, the SSOT field defaults and the generated docs table cannot drift apart.
THIRD_PARTY_URL_DEFAULTS = {
    "AUTOBOT_THIRD_PARTY_READER_BASE_URL": "https://r.jina.ai/",
    "AUTOBOT_THIRD_PARTY_SEARCH_BASE_URL": "https://s.jina.ai/",
}

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_THIRD_PARTY_FAST_PATHS_ENABLED",
        type=bool,
        default=False,
        description=(
            "Default for the admin opt-in that lets web fetch, link ingestion and content reach send URLs and "
            "search queries to a third-party reader or search service (#21850). Off by default: nothing leaves "
            "unasked. The saved web research setting overrides it (config.feature.third_party_fast_paths_enabled)."
        ),
        component="web_research",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_THIRD_PARTY_READER_BASE_URL",
        type=str,
        default=THIRD_PARTY_URL_DEFAULTS["AUTOBOT_THIRD_PARTY_READER_BASE_URL"],
        description=(
            "Base URL of the third-party reader service: GET <base><page url> returns the page as markdown. "
            "Used only when the third-party fast paths are enabled "
            "(config.feature.third_party_reader_base_url, #21850)."
        ),
        component="web_research",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_THIRD_PARTY_SEARCH_BASE_URL",
        type=str,
        default=THIRD_PARTY_URL_DEFAULTS["AUTOBOT_THIRD_PARTY_SEARCH_BASE_URL"],
        description=(
            "Base URL of the third-party search service: GET <base><url-encoded query> returns search results. "
            "Used only when the third-party fast paths are enabled "
            "(config.feature.third_party_search_base_url, #21850)."
        ),
        component="web_research",
    )
)
