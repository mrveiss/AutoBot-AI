# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What an administrator approved for a package (#17459), apart from the config a config write replaces.

An approval holds for the declaration it was made against: a package declaring anything else is granted nothing
until it is approved again. The stored approval is deleted by an unload or a reinstall only, so a worker still on
another version of the package cannot remove it; a plain disable keeps it, being an off switch. Writing and
removing one each need a durable audit entry naming the actor, as enable and disable do.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from typing import Any

from fastapi import HTTPException, status

from autobot_shared.logging_manager import get_logger
from autobot_shared.logging_once import log_once
from autobot_shared.principal import resolve_audit_actor_id
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.store_authority import system_of_record
from services.audit.taxonomy import AuditAction
from services.audit_logger import audit_log

logger = get_logger(__name__)

SYSTEM_OF_RECORD = system_of_record("plugin_capability_approval")

SYSTEM_ACTOR = "system"
APPROVAL_REMAINS = "; its stored approval could not be removed and remains"


def actor_of(user: dict) -> str:
    return resolve_audit_actor_id(user) or "unknown"


def _key(plugin_name: str) -> str:
    return f"plugin:grants:{plugin_name}"


async def _audit(action: AuditAction, plugin_name: str, actor: str, **details: Any) -> None:
    written = await audit_log(
        action,
        durable=True,
        user_id=actor,
        resource=f"plugin:{plugin_name}",
        details={"plugin": plugin_name, **details},
    )
    if not written:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "audit trail unavailable; approval not changed")


async def save_approval(plugin_name: str, approved: Iterable[str], declared: Iterable[str], actor: str) -> None:
    record = {"approved": sorted(approved), "declared": sorted(declared)}
    await _audit(AuditAction.PLUGIN_APPROVE, plugin_name, actor, capabilities=record["approved"])
    redis = await get_async_redis_client(database="main")
    await redis.set(_key(plugin_name), json.dumps(record))


async def approved_capabilities(plugin_name: str, declared: Iterable[str]) -> list[str]:
    """What is approved for a package declaring *declared*; nothing from an approval of another declaration."""
    redis = await get_async_redis_client(database="main")
    data = await redis.get(_key(plugin_name))
    if not data:
        return []
    record = json.loads(data)
    wanted = sorted(declared)
    if record["declared"] != wanted:
        # Once per declaration: the packages page reads this every few seconds.
        log_once(
            logger,
            logging.WARNING,
            f"approval:{plugin_name}:{','.join(wanted)}",
            "Package %s declares other capabilities than were approved: approve it anew",
            plugin_name,
        )
        return []
    return record["approved"]


async def forget_approval(plugin_name: str, actor: str) -> bool:
    """Delete the stored approval, if there is one; False, logged, when it remains."""
    try:
        redis = await get_async_redis_client(database="main")
        if await redis.get(_key(plugin_name)):
            await _audit(AuditAction.PLUGIN_APPROVAL_REMOVE, plugin_name, actor)
            await redis.delete(_key(plugin_name))
    except Exception as exc:  # noqa: BLE001 -- the caller goes on and reports it
        logger.error("The stored approval of package %s remains: %s", plugin_name, type(exc).__name__)
        return False
    return True


async def forget_earlier_approval(plugin_name: str, actor: str) -> None:
    """For an install: an earlier package's approval is not this one's, so one that stays refuses the install."""
    if not await forget_approval(plugin_name, actor):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "an earlier approval could not be removed")
