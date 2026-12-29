# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Recent VNC observations, kept in Redis (#24191).

A short rolling list per VNC type; nothing here is a durable record. An item holds its type, event, status and
time only: no address and no user name. A bridge worker has no Redis; it reads what the backend sent with the
call (:mod:`services.worker_call_context`).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List

from autobot_shared.env_utils import env_int_clamped
from autobot_shared.redis_client import get_async_redis_client
from services.worker_call_context import sent_values

BROWSER_VNC = "browser"
DESKTOP_VNC = "desktop"
VNC_TYPES = frozenset({BROWSER_VNC, DESKTOP_VNC})
MAX_OBSERVATIONS = 100
MAX_FIELD_CHARS = 64
_FIELDS = ("type", "event", "status")
OBSERVATION_TTL_S = env_int_clamped("AUTOBOT_VNC_OBSERVATION_TTL_S", 3600, 60, 86400)
_KEY_PREFIX = "autobot:vnc:observations:"


def _trimmed(observation: Dict[str, Any]) -> Dict[str, str]:
    """The stored form of *observation*: its short text fields, from the item or its ``data``, and the time."""
    data = observation.get("data")
    source = {**(data if isinstance(data, dict) else {}), **observation}
    item = {name: source[name][:MAX_FIELD_CHARS] for name in _FIELDS if isinstance(source.get(name), str)}
    if not item.get("type"):
        raise ValueError("an observation needs a type")
    return {**item, "timestamp": datetime.now(tz=timezone.utc).isoformat()}


async def _redis() -> Any:
    client = await get_async_redis_client(database="main")
    if client is None:
        raise RuntimeError("the VNC observation store is unavailable")
    return client


async def add_observation(vnc_type: str, observation: Dict[str, Any]) -> None:
    """The one write: trim *observation*, set its time, and keep the newest :data:`MAX_OBSERVATIONS`."""
    if vnc_type not in VNC_TYPES:
        raise ValueError("unknown VNC type")
    item = _trimmed(observation)
    key = f"{_KEY_PREFIX}{vnc_type}"
    async with (await _redis()).pipeline(transaction=True) as pipe:
        pipe.rpush(key, json.dumps(item, ensure_ascii=False))
        pipe.ltrim(key, -MAX_OBSERVATIONS, -1)
        pipe.expire(key, OBSERVATION_TTL_S)
        await pipe.execute()


async def recent_observations(vnc_type: str) -> List[Dict[str, Any]]:
    """The observations of *vnc_type*, oldest first. Raises when they cannot be read, never an empty guess."""
    key = f"{_KEY_PREFIX}{vnc_type}"
    if (sent := sent_values()) is not None:
        if key not in sent:
            raise RuntimeError("the backend sent no observations with this call")
        return sent[key]
    stored = await (await _redis()).lrange(key, 0, -1)
    return [json.loads(item) for item in stored]


async def observations_call_context(vnc_type: str) -> Dict[str, Any]:
    """The backend's read of *vnc_type*'s observations, for a worker-run call."""
    return {f"{_KEY_PREFIX}{vnc_type}": await recent_observations(vnc_type)}
