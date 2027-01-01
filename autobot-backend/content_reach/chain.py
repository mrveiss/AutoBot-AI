# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Content source fallback chain — mirrors llm_shared.fallback_chain (#10932)."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, replace

from content_reach.base import ContentBackend, ContentRequest
from services.web_search_privacy import outbound_query
from source_attribution import SourceKind


def outbound_request(request: ContentRequest) -> ContentRequest:
    """*request* with the query that may be sent (``anonymize_requests``, #19225)."""
    if request.prepared:
        return request
    return replace(request, query=outbound_query(request.query), prepared=True)


@dataclass
class ContentSourceChain:
    """Ordered primary+fallback backends for one content source."""

    source: str
    source_type: SourceKind
    backends: list[ContentBackend]
    #: Applied to a request before any backend of this chain sees it.
    prepare: Callable[[ContentRequest], ContentRequest] | None = None

    def backend_names(self) -> list[str]:
        """Return backend names in execution order."""
        return [b.name for b in self.backends]

    def reordered(self) -> "ContentSourceChain":
        """Apply AUTOBOT_CONTENT_CHAIN_<SOURCE> env override, if present."""
        env_key = f"AUTOBOT_CONTENT_CHAIN_{self.source.upper()}"
        spec = os.environ.get(env_key, "").strip()
        if not spec:
            return replace(self, backends=list(self.backends))

        wanted = [n.strip() for n in spec.split(",") if n.strip()]
        by_name = {b.name: b for b in self.backends}
        promoted = [by_name[n] for n in wanted if n in by_name]
        promoted_names = {b.name for b in promoted}
        remainder = [b for b in self.backends if b.name not in promoted_names]
        return replace(self, backends=promoted + remainder)
