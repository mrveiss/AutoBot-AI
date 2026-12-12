# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Ask the builtin updater to restart the user backend, so every worker loads each module exactly once (#22946).

Nothing in the backend re-executes a module in a running process: ``importlib.reload`` and ``sys.modules``
surgery reach only the worker that received the request, leave the others on the old code, and run a module's
import-time effects a second time. A change to loaded code takes effect by restarting the service, and this
is the ONE way the backend asks for that. It composes two primitives that already exist and adds no restart
mechanism of its own: the SLM role lookup (``SLMClient.get_role_owners``) and the SLM node service restart
(``SLMClient.node_service_action``, ``POST /api/nodes/{node_id}/services/{name}/restart``). That endpoint
records the backend's start time before it restarts the unit, exactly as the builtin updater does
(``record_backend_start``, #17421), so the plugin enable gate sees the same marker after either path.
Every node holding the backend role is restarted, so no node is left on old code.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass

import aiohttp

from autobot_shared.async_compat import fire_and_forget
from autobot_shared.backend_start_marker import BACKEND_UNIT
from autobot_shared.logging_manager import get_logger
from autobot_shared.restart_flush import RESPONSE_FLUSH_DELAY_SECONDS
from services.slm_client import get_slm_client

logger = get_logger(__name__)

#: The SLM role whose owner nodes run the user backend (the Redis manager reads its own role the same way).
BACKEND_ROLE = "backend"


class BackendRestartUnavailable(RuntimeError):
    """The SLM cannot be asked to restart the backend (no client, or no node holds the backend role)."""


@dataclass(frozen=True)
class BackendRestart:
    """Which nodes are restarting, and whether THIS request scheduled it or joined one already pending."""

    scheduled: bool
    nodes: tuple[str, ...]

    def describe(self) -> str:
        """One clause for a response message: the nodes, and whether this request started the restart."""
        where = ", ".join(self.nodes)
        return f"restart scheduled on {where}" if self.scheduled else f"restart already pending on {where}"


_lock = asyncio.Lock()
_pending: asyncio.Task | None = None
_pending_nodes: tuple[str, ...] = ()
#: ``started`` is True once the pending pass has begun sending restarts. A request after that needs a pass of its
#: own: the dispatched pass restarts a node that may already have loaded the code the request changed.
_dispatch = {"started": False}


async def _backend_node_ids() -> tuple[str, ...]:
    client = get_slm_client()
    if client is None:
        raise BackendRestartUnavailable("SLM client is not initialised")
    try:
        owners = (await client.get_role_owners()).get(BACKEND_ROLE) or []
    except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError) as exc:  # an SLM outage: 503, not 500
        logger.warning("SLM role lookup failed: %s", exc, exc_info=True)
        raise BackendRestartUnavailable("SLM role lookup failed") from exc
    if not owners:
        raise BackendRestartUnavailable(f"No node holds the '{BACKEND_ROLE}' role")
    return tuple(owners)


async def _restart_after_flush(nodes: tuple[str, ...], reason: str, after: asyncio.Task | None = None) -> None:
    if after is not None:
        await asyncio.wait([after])  # the earlier, already-dispatched pass finishes first
    await asyncio.sleep(RESPONSE_FLUSH_DELAY_SECONDS)
    _dispatch["started"] = True
    client = get_slm_client()
    if client is None:
        logger.error("Backend restart (%s) not sent: the SLM client is gone", reason)
        return
    for node_id in nodes:
        logger.warning("Restarting %s on %s: %s", BACKEND_UNIT, node_id, reason)
        try:
            await client.node_service_action(node_id, BACKEND_UNIT, "restart")
        except Exception as exc:  # noqa: BLE001 - one node failing must not leave the others on old code
            logger.error("Restart of %s on %s failed: %s", BACKEND_UNIT, node_id, exc)


async def schedule_backend_restart(reason: str) -> BackendRestart:
    """Schedule one restart of every backend node after the current response.

    Requests made while one is pending and not yet dispatched join it (``scheduled=False``); one made after
    dispatch started gets its own pass, queued behind the current one. The check, the node lookup and the
    assignment sit under one lock, so concurrent requests cannot schedule two restarts. Raises
    ``BackendRestartUnavailable`` when the SLM cannot be asked, so a caller reports that rather than
    claiming a restart.
    """
    global _pending, _pending_nodes  # noqa: PLW0603
    async with _lock:
        running = _pending is not None and not _pending.done()
        if running and not _dispatch["started"]:
            return BackendRestart(scheduled=False, nodes=_pending_nodes)
        _pending_nodes = await _backend_node_ids()
        _dispatch["started"] = False
        _pending = fire_and_forget(
            _restart_after_flush(_pending_nodes, reason, _pending if running else None), name="backend-restart"
        )
        return BackendRestart(scheduled=True, nodes=_pending_nodes)
