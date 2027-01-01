# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""ContentSourceRegistry — probe-cached, circuit-breaker-guarded chain execution (#10932)."""

from __future__ import annotations

import asyncio
import os
import time

from autobot_shared.circuit_breaker import CircuitBreakerOpenError, get_circuit_breaker_manager
from autobot_shared.logging_manager import get_logger
from autobot_shared.singleton_factory import lazy_singleton
from content_reach.base import ContentReachResult, ContentRequest
from content_reach.chain import ContentSourceChain
from source_attribution import SourceKind, track_source

logger = get_logger(__name__)


def _parse_probe_ttl() -> float:
    """Read AUTOBOT_CONTENT_PROBE_TTL_S from env; fall back to 30.0 on bad or non-positive value."""
    raw = os.environ.get("AUTOBOT_CONTENT_PROBE_TTL_S", "")  # ssot-config-exempt: unset
    if raw:
        try:
            value = float(raw)
        except ValueError:
            logger.warning("AUTOBOT_CONTENT_PROBE_TTL_S=%r is not a valid float; using 30.0", raw)
            return 30.0
        if value <= 0:
            logger.warning("AUTOBOT_CONTENT_PROBE_TTL_S=%r is non-positive; using 30.0", raw)
            return 30.0
        return value
    return 30.0


# Liveness-probe cache TTL — env-overridable per CLAUDE.md "never hard-code cache TTL".
_PROBE_TTL_S: float = _parse_probe_ttl()


class ContentSourceRegistry:
    """Maps content sources to fallback chains and executes them resiliently."""

    def __init__(self) -> None:
        self._chains: dict[str, ContentSourceChain] = {}
        self._probe_cache: dict[str, tuple[float, bool]] = {}

    def register_chain(self, chain: ContentSourceChain) -> None:
        """Register (or overwrite) the chain for a source."""
        self._chains[chain.source] = chain

    def get_chain(self, source: str) -> ContentSourceChain | None:
        """Return the chain for a source, or None."""
        return self._chains.get(source)

    def list_sources(self) -> dict[str, list[str]]:
        """Return {source: [backend names in order]} for all registered sources."""
        return {source: chain.backend_names() for source, chain in self._chains.items()}

    def clear(self) -> None:
        """Remove all chains and cached probes (test helper)."""
        self._chains.clear()
        self._probe_cache.clear()

    async def _is_live(self, backend) -> bool:
        cached = self._probe_cache.get(backend.name)
        now = time.monotonic()
        if cached is not None and now - cached[0] < _PROBE_TTL_S:
            return cached[1]
        try:
            live = await backend.probe()
        except Exception as exc:  # a probe must never crash the registry
            logger.warning("content_reach probe %s raised %s: %s", backend.name, type(exc).__name__, exc)
            live = False
        self._probe_cache[backend.name] = (now, live)
        return live

    async def probe_all(self) -> dict[str, list[str]]:
        """Return {source: [live backend names]} — all (source, backend) pairs probed concurrently.

        A backend that ``fetch`` skips under the saved settings is not listed: it serves nothing (#19225).
        """
        # Collect all (source, backend) pairs preserving per-source order.
        pairs: list[tuple[str, object]] = [
            (source, backend) for source, chain in self._chains.items() for backend in chain.backends
        ]
        if not pairs:
            return {}

        live_flags: list[bool] = await asyncio.gather(*[self._is_live(b) for _, b in pairs])

        result: dict[str, list[str]] = {}
        for (source, backend), is_live in zip(pairs, live_flags):
            if source not in result:
                result[source] = []
            if is_live and not backend.skip_reason():
                result[source].append(backend.name)
        return result

    async def fetch(self, source: str, request: ContentRequest) -> ContentReachResult:
        """Run the source's chain primary->fallback and return the first success."""
        chain = self.get_chain(source)
        if chain is None:
            return ContentReachResult.failure(SourceKind.WEB_SEARCH, f"unknown source: {source}")

        chain = chain.reordered()
        request.source = source
        if chain.prepare:
            request = chain.prepare(request)
        manager = get_circuit_breaker_manager()
        last_detail = "no backend attempted"
        skipped: list[str] = []

        for backend in chain.backends:
            if reason := backend.skip_reason():
                skipped.append(reason)
                continue
            if not await self._is_live(backend):
                last_detail = f"{backend.name}: probe failed"
                continue

            breaker = manager.get_breaker(f"content_reach:{backend.name}")
            try:
                result = await breaker.call_async(backend.fetch, request)
            except CircuitBreakerOpenError:
                last_detail = f"{backend.name}: circuit open"
                continue
            except Exception as exc:
                last_detail = f"{backend.name}: {type(exc).__name__}: {exc}"
                self._probe_cache.pop(backend.name, None)  # force re-probe after a live failure
                continue

            if result.success:
                track_source(
                    chain.source_type,
                    (result.text or "")[:500],
                    reliability=result.reliability,
                    metadata={
                        "backend": backend.name,
                        "url": result.url,
                        "source": source,
                        **result.metadata,
                    },
                )
                return result

            last_detail = f"{backend.name}: unsuccessful result"

        detail = "; ".join([last_detail, *skipped])
        return ContentReachResult.failure(chain.source_type, f"all backends failed ({detail})")


get_content_source_registry = lazy_singleton(ContentSourceRegistry)
