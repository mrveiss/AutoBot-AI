# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one Redis cache of the code analyzers' results (#24526).

An analyzer names the keys it owns (``CACHE_PATTERN``) and, if not one hour, their expiry
(``CACHE_TTL``). A Redis fault never stops an analysis; it is warned about once per run.
"""

import json
from typing import Any

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_mixin import AsyncRedisAttributeMixin
from autobot_shared.redis_scan import REDIS_SCAN_COUNT, scan_keys
from autobot_shared.ssot_constants import TTL_1_HOUR

logger = get_logger(__name__)


class AnalysisResultCacheMixin(AsyncRedisAttributeMixin):
    """Write an analyzer's results to Redis and clear the keys it owns."""

    #: Keys the analyzer owns, e.g. ``"api_analysis:*"``; None for one that never clears.
    CACHE_PATTERN: str | None = None
    CACHE_TTL: int = TTL_1_HOUR
    _cache_fault_logged = False

    async def _cache_results(self, key: str, results: Any) -> None:
        """Store *results* under *key*: bytes as they are, anything else as JSON."""
        try:
            await self._ensure_redis()
            if self.redis_client:
                value = results if isinstance(results, bytes) else json.dumps(results, default=str)
                await self.redis_client.setex(key, self.CACHE_TTL, value)
        except Exception as e:
            self._report_cache_fault("cache results", e)

    async def _clear_cache(self) -> None:
        """Delete every key matching ``CACHE_PATTERN``; this starts a run."""
        self._cache_fault_logged = False
        if self.CACHE_PATTERN is None:
            return
        try:
            await self._ensure_redis()
            if self.redis_client:
                keys = await scan_keys(self.redis_client, self.CACHE_PATTERN)
                for start in range(0, len(keys), REDIS_SCAN_COUNT):
                    await self.redis_client.delete(*keys[start : start + REDIS_SCAN_COUNT])
        except Exception as e:
            self._report_cache_fault("clear cache", e)

    def _report_cache_fault(self, action: str, error: Exception) -> None:
        """Warn on the first fault of a run; later ones go to debug."""
        log = logger.debug if self._cache_fault_logged else logger.warning
        self._cache_fault_logged = True
        log("Failed to %s: %s", action, error)
