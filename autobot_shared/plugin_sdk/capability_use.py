# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The audit trail of capability use (#17459).

One entry per package, capability, operation and outcome in an interval, with how many uses it stands for, so a
hook on a hot path does not write on every call. A refusal is written the first time at once and logged.
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client

logger = get_logger(__name__)

AUDIT_STREAM = "plugin:capability:audit"
AUDIT_INTERVAL_S = env_float_clamped("AUTOBOT_PLUGIN_AUDIT_INTERVAL_S", 60.0, min_v=1.0, max_v=3600.0)
_Key = tuple[str, str, str, bool]  # package, capability, operation, granted


@dataclass
class _Count:
    pending: int = 0
    written_at: float | None = None


class UsageRecorder:
    """Counts uses and writes them to the audit stream; never raises into the caller."""

    def __init__(self) -> None:
        self._counts: dict[_Key, _Count] = {}
        self._lock = threading.Lock()

    def record(self, plugin_name: str, capability: str, operation: str, granted: bool) -> None:
        key = (plugin_name, capability, operation, granted)
        now = time.monotonic()
        with self._lock:
            count = self._counts.setdefault(key, _Count())
            count.pending += 1
            if count.written_at is not None and now - count.written_at < AUDIT_INTERVAL_S:
                return
        if not granted:
            logger.warning("Package %s was refused %s for '%s': not granted", plugin_name, capability, operation)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return  # no loop in this thread: the count waits for the next use or flush
        fire_and_forget(self._write(key), name="plugin-capability-audit")

    async def flush(self, plugin_name: str | None = None) -> None:
        """Write what is counted and not yet written."""
        with self._lock:
            keys = [k for k, c in self._counts.items() if c.pending and plugin_name in (None, k[0])]
        for key in keys:
            await self._write(key)

    async def _write(self, key: _Key) -> None:
        with self._lock:
            count = self._counts[key]
            uses, count.pending, count.written_at = count.pending, 0, time.monotonic()
        if not uses:
            return
        plugin_name, capability, operation, granted = key
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "plugin_name": plugin_name,
            "capability": capability,
            "granted": str(granted),
            "operation": operation,
            "metadata": str({"uses": uses}),
        }
        try:
            redis = await get_async_redis_client(database="main")
            if redis is None:
                raise RuntimeError("Redis unavailable")
            await redis.xadd(AUDIT_STREAM, entry, maxlen=10000)  # type: ignore[arg-type]
        except Exception as exc:  # noqa: BLE001 -- the audit never breaks the work it records
            logger.error("Capability audit entry for %s not written: %s", plugin_name, type(exc).__name__)
            with self._lock:
                count.pending += uses
