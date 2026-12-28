# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the backend reads for a worker-run tool and sends beside the call (#24191).

A bridge worker is started without Redis settings or credentials. A bridge declares, per tool, what the backend
reads for it; the dispatcher sends that with the call, and in the worker the same read functions answer from it.
"""

from __future__ import annotations

import importlib
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Awaitable, Callable, Dict, Iterator, Optional, Tuple

from autobot_shared.logging_manager import get_logger
from autobot_shared.rate_limiter import RateLimiter
from autobot_shared.security.failure_description import describe_failure

logger = get_logger(__name__)

#: Takes the call's arguments as the model sent them; returns entries keyed by the read that will use them.
Reader = Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]

#: Bridge -> the module declaring its readers. Loaded by name on first use, as a worker loads its bridge, so a
#: process that only dispatches has them too. This depends on ``api`` at run time, on purpose: the layer check does
#: not see names, so a reviewer has to.
_CONTEXT_MODULES = {"browser_mcp": "api.browser_mcp_context", "vnc_mcp": "api.vnc_mcp_context"}
#: The entry that carries a rate-limit slot the backend took for this one call.
RATE_SLOT_KEY = "rate_slot"

_READERS: Dict[Tuple[str, str], Reader] = {}
_SENT: ContextVar[Optional[Dict[str, Any]]] = ContextVar("worker_call_context", default=None)


def declare_call_context(bridge: str, tool_name: str, reader: Reader) -> None:
    """Say what the backend reads for *tool_name* before the call goes to a worker."""
    _READERS[(bridge, tool_name)] = reader


async def read_call_context(bridge: str, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """The backend's side. Empty when nothing is declared or the read fails; the worker then fails closed."""
    try:
        if module := _CONTEXT_MODULES.get(bridge):
            importlib.import_module(module)
        if (reader := _READERS.get((bridge, tool_name))) is None:
            return {}
        return await reader(arguments)
    except Exception as exc:  # noqa: BLE001 - what was not read is absent, never guessed
        logger.error("Could not read the call context of %s: %s", tool_name, describe_failure(exc))
        return {}


@contextmanager
def sent_call_context(values: Any) -> Iterator[None]:
    """The worker's side: what came with this one call, for as long as it runs."""
    token = _SENT.set(dict(values) if isinstance(values, dict) else {})
    try:
        yield
    finally:
        _SENT.reset(token)


def sent_values() -> Optional[Dict[str, Any]]:
    """What the backend sent with the running call; None outside a worker, where the store is read."""
    return _SENT.get()


class SlotRateLimiter(RateLimiter):
    """A bridge's rate limit. In a worker it answers with the slot the backend took for the call."""

    async def acquire_window(
        self, key: str, max_requests: int, window_seconds: int, wait: bool = False, log_label: str | None = None
    ) -> bool:
        if (sent := sent_values()) is not None:
            return sent.get(RATE_SLOT_KEY) is True
        return await super().acquire_window(key, max_requests, window_seconds, wait, log_label)
