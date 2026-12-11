# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Ask the builtin updater to restart the user backend, so every worker loads each module exactly once (#22946).

Nothing in the backend re-executes a module in a running process: ``importlib.reload`` and ``sys.modules``
surgery reach only the worker that received the request, leave the others on the old code, and run a module's
import-time effects a second time. A change to loaded code takes effect by restarting the service, and this
is the ONE way the backend asks for that. It composes two primitives that already exist and adds no restart
mechanism of its own: the SLM role lookup (``SLMClient.get_role_owners``) and the SLM service action the
builtin updater and the Redis service manager use (``SLMClient.node_service_action``, which reaches
``POST /api/nodes/{node_id}/services/{name}/restart``).
"""

from __future__ import annotations

import asyncio

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.backend_start_marker import BACKEND_UNIT
from autobot_shared.logging_manager import get_logger
from services.slm_client import get_slm_client

logger = get_logger(__name__)

#: The SLM role whose owner node runs the user backend (the Redis manager reads its own role the same way).
BACKEND_ROLE = "backend"
#: Seconds the restart waits so the HTTP response that scheduled it reaches the client first.
_RESPONSE_FLUSH_DELAY_S = 1.0


class BackendRestartUnavailable(RuntimeError):
    """The SLM cannot be asked to restart the backend (no client, or no node holds the backend role)."""


_pending: asyncio.Task | None = None


async def _backend_node_id() -> str:
    client = get_slm_client()
    if client is None:
        raise BackendRestartUnavailable("SLM client is not initialised")
    owners = (await client.get_role_owners()).get(BACKEND_ROLE) or []
    if not owners:
        raise BackendRestartUnavailable(f"No node holds the '{BACKEND_ROLE}' role")
    return owners[0]


async def _restart_after_flush(node_id: str, reason: str) -> None:
    await asyncio.sleep(_RESPONSE_FLUSH_DELAY_S)
    logger.warning("Restarting %s on %s: %s", BACKEND_UNIT, node_id, reason)
    client = get_slm_client()
    if client is None:
        logger.error("Backend restart (%s) not sent: the SLM client is gone", reason)
        return
    await client.node_service_action(node_id, BACKEND_UNIT, "restart")


async def schedule_backend_restart(reason: str) -> bool:
    """Schedule one backend restart after the current response; True when scheduled, False when one is pending.

    Requests made while a restart is already scheduled coalesce into it. Raises ``BackendRestartUnavailable``
    when the SLM cannot be asked, so a caller reports that rather than claiming a restart.
    """
    global _pending  # noqa: PLW0603
    if _pending is not None and not _pending.done():
        return False
    node_id = await _backend_node_id()
    _pending = fire_and_forget(_restart_after_flush(node_id, reason), name="backend-restart")
    return True
