# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Desktop control-lock: per-session agent<->human input arbitration.

Issue #12002 (#11506 T1): x11vnc attaches to the SAME canonical display the
agent drives via xdotool (see gui_controller.CANONICAL_DISPLAY and
api.vnc_manager.start_vnc_server). Without arbitration, a human taking over
the noVNC session and the agent both feed the same X input queue at once.

This module is the single source of truth for "who currently owns desktop
input". State is stored in Redis (not an in-process dict) so the lock is
shared across every backend worker/process, keyed by session_id: the id of the
desktop being driven. The agent's desktop tools and the desktop page use one
control lock.

Architecture note: human input reaches the desktop over the raw VNC/RFB
WebSocket proxy (api.vnc_proxy.websocket_proxy), which forwards binary
protocol frames straight to the VNC server -- it never calls into
api.vnc_manager's xdotool endpoints. Gating therefore only needs to happen
on the AGENT's actuation entrypoints (api.vnc_manager, api.vnc_mcp, gui_controller); human
input is never routed through those functions and is never gated.

Auto-detection of "human is actively sending RFB frames" would require
parsing the binary VNC protocol inside the WebSocket proxy hot path -- out
of scope here (see PR description). Control is therefore explicit
(acquire/release, e.g. a "Take control" / "Release" UI toggle) backed by an
idle-TTL: the lock auto-expires if it is never refreshed, so a human who
navigates away or closes the tab does not permanently mute the agent.
"""

import json

from autobot_shared.env_utils import env_int
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.time_utils import utc_timestamp
from services.worker_call_context import sent_values

logger = get_logger(__name__)

# Env-driven idle-TTL (seconds): if the lock is not refreshed (re-acquired)
# within this window, it auto-expires and the agent resumes. Never hardcode
# -- override via AUTOBOT_DESKTOP_CONTROL_LOCK_TTL_SECONDS.
DESKTOP_CONTROL_LOCK_TTL_SECONDS: int = env_int("AUTOBOT_DESKTOP_CONTROL_LOCK_TTL_SECONDS", 120)

_LOCK_KEY_PREFIX = "autobot:desktop:control_lock:"

MUTED_BY_PERSON = "Muted: a person is in control of the desktop."
LOCK_UNREADABLE = "Refused: the desktop control lock could not be read, so nothing was done."

# Atomic compare-owner-and-delete. Runs entirely inside Redis (single
# command from the client's perspective) so there is no GET-then-DELETE
# window for a concurrent acquire to land in between (#12002 review fix):
# without this, owner A releasing while owner B's takeover interleaves
# between A's read and A's delete would let A's stale DELETE remove B's
# freshly-acquired lock. Returns: 'OK' (deleted), 'NONE' (no lock held), or
# the raw current record JSON (owner mismatch -- caller still holds it).
_RELEASE_LUA_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
if not raw then
  return 'NONE'
end
local ok, data = pcall(cjson.decode, raw)
if not ok or data.owner ~= ARGV[1] then
  return raw
end
redis.call('DEL', KEYS[1])
return 'OK'
"""


def _lock_key(session_id: str) -> str:
    """Build the Redis key for a session's control lock."""
    return f"{_LOCK_KEY_PREFIX}{session_id}"


async def _get_lock_record(session_id: str) -> tuple[dict | None, bool]:
    """Read the raw lock record for a session.

    Returns:
        (record, redis_ok). ``record`` is None when no lock is held (or on
        error). ``redis_ok`` is False when Redis itself could not be reached
        (as opposed to "reached but no lock present"). A bridge worker has no
        Redis: it answers from what the backend sent with the call (#24191),
        and nothing sent reads as unreachable.
    """
    key = _lock_key(session_id)
    if (sent := sent_values()) is not None:
        record, redis_ok = sent.get(key, (None, False))
        return record, redis_ok
    try:
        redis = await get_async_redis_client(database="main")
        if redis is None:
            return None, False
        raw = await redis.get(key)
        if raw is None:
            return None, True
        return json.loads(raw), True
    except Exception as e:
        logger.error("desktop_control_lock: Redis error reading %s: %s", key, e)
        return None, False


async def control_lock_call_context(session_id: str) -> dict:
    """The backend's read of a session's lock, for a worker-run call (#24191)."""
    return {_lock_key(session_id): list(await _get_lock_record(session_id))}


async def acquire_human_control(session_id: str, owner: str) -> dict:
    """Acquire (or refresh) the human control lock for a session.

    Always overwrites any existing lock -- takeover is intentionally
    permissive (the last human to click "Take control" wins); this mirrors
    a single shared desktop with one human-observable session.

    Returns:
        {"success", "owner", "human_active", "message", "ttl_seconds"}
    """
    key = _lock_key(session_id)
    record = {
        "owner": owner,
        "acquired_at": utc_timestamp(),
    }
    try:
        redis = await get_async_redis_client(database="main")
        if redis is None:
            logger.error("desktop_control_lock: Redis unavailable, cannot acquire lock for %s", session_id)
            return {
                "success": False,
                "owner": owner,
                "human_active": False,
                "message": "Redis unavailable; control lock could not be acquired",
                "ttl_seconds": DESKTOP_CONTROL_LOCK_TTL_SECONDS,
            }
        await redis.set(key, json.dumps(record, ensure_ascii=False), ex=DESKTOP_CONTROL_LOCK_TTL_SECONDS)
        logger.info(
            "desktop_control_lock: acquired session=%s owner=%s ttl=%ss",
            session_id,
            owner,
            DESKTOP_CONTROL_LOCK_TTL_SECONDS,
        )
        return {
            "success": True,
            "owner": owner,
            "human_active": True,
            "message": f"Control acquired by {owner}",
            "ttl_seconds": DESKTOP_CONTROL_LOCK_TTL_SECONDS,
        }
    except Exception as e:
        logger.error("desktop_control_lock: Redis error acquiring %s: %s", key, e)
        return {
            "success": False,
            "owner": owner,
            "human_active": False,
            "message": "Internal server error acquiring control lock",
            "ttl_seconds": DESKTOP_CONTROL_LOCK_TTL_SECONDS,
        }


async def release_human_control(session_id: str, owner: str) -> dict:
    """Release the human control lock for a session.

    Only the current owner may release the lock. This is a single atomic
    Redis Lua EVAL (compare-owner-and-delete) -- NOT a separate GET followed
    by a DELETE -- so there is no window for a concurrent acquire_human_control()
    to land in between the check and the delete (#12002 review fix: a
    non-atomic GET-then-DELETE let a stale release remove a freshly-acquired
    lock belonging to a different owner).

    Returns:
        {"success", "owner", "human_active", "message"}
    """
    key = _lock_key(session_id)
    try:
        redis = await get_async_redis_client(database="main")
        if redis is None:
            logger.error("desktop_control_lock: Redis unavailable, cannot release lock for %s", session_id)
            return {
                "success": False,
                "owner": None,
                "human_active": True,
                "message": "Redis unavailable; control lock could not be released",
            }
        result = await redis.eval(_RELEASE_LUA_SCRIPT, 1, key, owner)
        result = decode_redis_value(result)

        if result == "OK":
            logger.info("desktop_control_lock: released session=%s owner=%s", session_id, owner)
            return {
                "success": True,
                "owner": None,
                "human_active": False,
                "message": "Control released",
            }
        if result == "NONE":
            return {
                "success": True,
                "owner": None,
                "human_active": False,
                "message": "No active control lock to release",
            }

        # Owner mismatch -- `result` is the raw JSON of whoever currently
        # holds the lock (possibly a different owner who took over in the
        # window before this call reached Redis).
        current_record = json.loads(result)
        logger.warning(
            "desktop_control_lock: release denied session=%s requester=%s owner=%s",
            session_id,
            owner,
            current_record.get("owner"),
        )
        return {
            "success": False,
            "owner": current_record.get("owner"),
            "human_active": True,
            "message": "Control lock is held by another user",
        }
    except Exception as e:
        logger.error("desktop_control_lock: Redis error releasing %s: %s", key, e)
        return {
            "success": False,
            "owner": None,
            "human_active": True,
            "message": "Internal server error releasing control lock",
        }


async def is_human_active(session_id: str) -> bool:
    """Return True when a human currently holds the control lock.

    Fails SAFE: if Redis cannot be reached, this returns True (mute the
    agent) rather than False -- an availability blip on the state store
    must never let the agent silently regain input control while the
    control-lock state is unknown.
    """
    record, redis_ok = await _get_lock_record(session_id)
    if not redis_ok:
        logger.error(
            "desktop_control_lock: Redis unavailable for session %s, failing safe (muting agent actuation)",
            session_id,
        )
        return True
    return record is not None


async def is_actuation_muted(session_id: str, caller: str | None = None) -> bool:
    """Return True when actuation should be muted for this caller.

    Issue #12002 review fix: the agent's MCP path must ALWAYS yield to any
    human holding the lock, but a human's OWN admin-toolbar REST calls
    (api.vnc_manager's /click, /type, /key, /scroll, /drag) must not be
    muted by their own takeover.

    - ``caller=None`` (the agent's MCP path, api.vnc_mcp.py): unconditional
      -- muted whenever ANY human holds the lock. Equivalent to
      ``is_human_active(session_id)``.
    - ``caller=<username>`` (human REST toolbar, api.vnc_manager.py): muted
      only when a DIFFERENT human holds the lock; the lock owner's own
      toolbar keeps working while they hold control.
    """
    if caller is None:
        return await is_human_active(session_id)
    record, redis_ok = await _get_lock_record(session_id)
    if not redis_ok:
        logger.error(
            "desktop_control_lock: Redis unavailable for session %s, failing safe (muting actuation)",
            session_id,
        )
        return True
    return record is not None and record.get("owner") != caller


async def input_refusal(session_id: str) -> str | None:
    """Why the agent must send no input now: a person holds the lock, or it could not be read. None when it may."""
    state = await get_control_lock_state(session_id)
    if not state["redis_available"]:
        return LOCK_UNREADABLE
    return MUTED_BY_PERSON if state["human_active"] else None


async def get_lock_owner(session_id: str) -> str | None:
    """Return the current lock owner for a session, or None if unheld."""
    record, _ = await _get_lock_record(session_id)
    return record.get("owner") if record else None


async def get_control_lock_state(session_id: str) -> dict:
    """Return the full control-lock state for a session (status/MCP use).

    Returns:
        {"session_id", "human_active", "owner", "acquired_at", "redis_available"}
    """
    record, redis_ok = await _get_lock_record(session_id)
    human_active = (not redis_ok) or (record is not None)
    return {
        "session_id": session_id,
        "human_active": human_active,
        "owner": record.get("owner") if record else None,
        "acquired_at": record.get("acquired_at") if record else None,
        "redis_available": redis_ok,
    }
