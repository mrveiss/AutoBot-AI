# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the ``vnc_mcp`` tools read from the backend, declared per tool for a worker-run call (#24191).

Each function answers from the call's context in a worker and reads the source itself in the backend process.
"""

from __future__ import annotations

from typing import Any, Dict

import aiohttp

from api.desktop_control_lock import DEFAULT_DESKTOP_SESSION_ID, control_lock_call_context
from api.vnc_proxy import probe_vnc_status
from autobot_shared.env_utils import env_float_clamped
from autobot_shared.http_client import get_http_client
from autobot_shared.http_egress_guard import EGRESS_POLICY
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.ssot_config import config
from services.vnc_observations import BROWSER_VNC, VNC_TYPES, observations_call_context, recent_observations
from services.worker_call_context import declare_call_context, sent_values

logger = get_logger(__name__)

_HEALTH_KEY = "vnc:browser_health"
_BROWSER_HEALTH_TIMEOUT_S = env_float_clamped("AUTOBOT_BROWSER_VM_HEALTH_TIMEOUT_S", 5.0, positive_finite=True)
_UNREAD = "could not be read"


def _status_key(vnc_type: str) -> str:
    return f"vnc:status:{vnc_type}"


async def vnc_status(vnc_type: str) -> Dict[str, Any]:
    """Whether *vnc_type*'s server answers: ``accessible``, ``status`` and, on failure, ``error``. No address."""
    if (sent := sent_values()) is not None:
        return sent.get(_status_key(vnc_type)) or {"accessible": False, "error": f"VNC status {_UNREAD}"}
    try:
        found = await probe_vnc_status(vnc_type)
    except Exception as exc:  # noqa: BLE001 - also no registered desktop node
        logger.warning("VNC status of %s: %s", vnc_type, describe_failure(exc))
        return {"accessible": False, "error": f"VNC status {_UNREAD}"}
    return {name: found[name] for name in ("accessible", "status", "error") if name in found}


async def playwright_state() -> Dict[str, Any]:
    """The browser service's health; empty when it answers with another status."""
    if (sent := sent_values()) is not None:
        return sent.get(_HEALTH_KEY, {"error": f"browser state {_UNREAD}"})
    try:
        async with await get_http_client().get(
            f"{config.browser_service_url}/health",
            timeout=aiohttp.ClientTimeout(total=_BROWSER_HEALTH_TIMEOUT_S),
            guard_egress=EGRESS_POLICY,
        ) as response:
            if response.status != 200:
                return {}
            data = await response.json()
        return {"healthy": data.get("status") == "healthy", "browser_connected": data.get("browser_connected", False)}
    except Exception as exc:  # noqa: BLE001 - reported in the answer, never left out
        logger.warning("Failed to get Playwright state: %s", describe_failure(exc))
        return {"error": f"browser state {_UNREAD}"}


async def browser_vnc_state() -> Dict[str, Any]:
    """The browser VNC's status and latest observations; a failed observation read keeps the status."""
    state = await vnc_status(BROWSER_VNC)
    try:
        state["recent_observations"] = (await recent_observations(BROWSER_VNC))[-5:]
    except Exception as exc:  # noqa: BLE001 - said in the answer
        logger.warning("Failed to read VNC observations: %s", describe_failure(exc))
        state["recent_observations_error"] = f"VNC observations {_UNREAD}"
    return state


async def _input_lock(arguments: Dict[str, Any]) -> Dict[str, Any]:
    session_id = arguments.get("session_id")
    return await control_lock_call_context(session_id if isinstance(session_id, str) else DEFAULT_DESKTOP_SESSION_ID)


async def _screen_lock(_arguments: Dict[str, Any]) -> Dict[str, Any]:
    return await control_lock_call_context(DEFAULT_DESKTOP_SESSION_ID)


async def _activity(arguments: Dict[str, Any]) -> Dict[str, Any]:
    vnc_type = arguments.get("vnc_type", BROWSER_VNC)
    return await observations_call_context(vnc_type) if vnc_type in VNC_TYPES else {}


async def _status(arguments: Dict[str, Any]) -> Dict[str, Any]:
    vnc_type = arguments.get("vnc_type", BROWSER_VNC)
    return {_status_key(vnc_type): await vnc_status(vnc_type)} if vnc_type in VNC_TYPES else {}


async def _browser_context(_arguments: Dict[str, Any]) -> Dict[str, Any]:
    found = {_HEALTH_KEY: await playwright_state(), _status_key(BROWSER_VNC): await vnc_status(BROWSER_VNC)}
    try:
        found.update(await observations_call_context(BROWSER_VNC))
    except Exception as exc:  # noqa: BLE001 - the worker then says the observations could not be read
        logger.warning("Failed to read VNC observations: %s", describe_failure(exc))
    return found


for _tool in ("desktop_mouse_click", "desktop_keyboard_type", "desktop_special_key", "desktop_control_status"):
    declare_call_context("vnc_mcp", _tool, _input_lock)
declare_call_context("vnc_mcp", "desktop_observe_state", _screen_lock)
declare_call_context("vnc_mcp", "observe_vnc_activity", _activity)
declare_call_context("vnc_mcp", "check_vnc_status", _status)
declare_call_context("vnc_mcp", "get_browser_vnc_context", _browser_context)
