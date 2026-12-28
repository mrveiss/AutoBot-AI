# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Health probe for the users database (#23431): people cannot sign in without it."""

from __future__ import annotations

from fastapi import Request

from api.system_health import ComponentHealth, KnownProbes, register_health_probe
from user_management.database import check_database_health


@register_health_probe(KnownProbes.USERS_DATABASE)
async def probe_users_database(request: Request | None = None) -> ComponentHealth:
    """``not_applicable`` without a users database; a slow answer is ``degraded``, as slow is all that is known."""
    health = await check_database_health()
    if health["status"] == "disabled":
        return ComponentHealth(name=KnownProbes.USERS_DATABASE, status="not_applicable", detail="no users database")
    if health["status"] == "healthy":
        return ComponentHealth(name=KnownProbes.USERS_DATABASE, status="ok", data={"pool": health["pool"]})
    status = "degraded" if health["error"] == TimeoutError.__name__ else "down"
    return ComponentHealth(name=KnownProbes.USERS_DATABASE, status=status, detail=f"no answer: {health['error']}")
