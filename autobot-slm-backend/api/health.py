# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
SLM Health API Routes
"""

import logging
import os
import time
from pathlib import Path

import psutil
from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from typing_extensions import Annotated

from models.database import Node, NodeStatus
from models.schemas import SystemMetrics
from models.schemas_health import HealthResponse
from services.auth import get_current_user
from services.database import get_db
from services.frontend_bundle_health import frontend_bundle_status
from services.role_manifest_errors import manifest_errors
from user_management.database import users_databases_health

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])

START_TIME = time.time()
VERSION = "1.0.0"

# #15462: the static, dependency-free recovery page. This router already owns
# "is the served frontend broken" (frontend_bundle_status below, wired into
# /api/health as the `frontend` field) — the recovery surface for that exact
# condition belongs beside the probe that detects it, on the same ungated
# router, rather than a separate router main.py has to know about and the
# #14339 ungated-router registry has to track a second entry for.
_RECOVERY_PAGE = Path(__file__).resolve().parent.parent / "static" / "recovery.html"


async def _check_redis_health() -> str:
    """Actively probe the 'main' Redis database (#14299).

    A backend whose circuit breaker is open on its primary datastore was
    invisible to every roll-up — this node stayed `online` and this very
    endpoint answered "healthy" purely because it never looked at Redis at
    all. ``get_async_redis_client`` goes through the SAME circuit breaker
    ``get_async_client`` does, so once a config/connection error has opened
    it (see ``connection_manager._check_circuit_breaker``), this returns
    immediately without re-attempting a connection or re-logging — it is not
    an extra source of the retry-storm #14299 also reports.
    """
    try:
        from autobot_shared.redis_client import get_async_redis_client, get_redis_health

        client = await get_async_redis_client(database="main")
        if client is not None:
            return "healthy"

        # #14299: distinguish "resolved to nothing configured" (a config
        # error — REDIS_HOST/vm.redis needs to be set, will not fix itself)
        # from every other reason get_async_redis_client can return None
        # (Redis disabled, or a genuine connection failure). A bare
        # "unhealthy" collapses both into one status an operator cannot act
        # on without reading the backend's own logs.
        last_error = str(
            get_redis_health().get("databases", {}).get("main", {}).get("metrics", {}).get("last_error", "")
        )
        if "configuration error" in last_error:
            return "unhealthy: redis configuration error — see backend logs"
        return "unhealthy"
    except Exception as exc:
        logger.error("Redis health check failed: %s", exc)
        return "unhealthy"


@router.get("/health", response_model=HealthResponse)
async def health_check(
    db: Annotated[AsyncSession, Depends(get_db)],
) -> HealthResponse:
    """Public health check endpoint."""
    # #23431: before the first query below, so that a slow answer here keeps no connection of the SLM database waiting.
    users = {name: found["status"] for name, found in (await users_databases_health()).items()}
    try:
        online_count = await db.execute(select(func.count(Node.id)).where(Node.status == NodeStatus.ONLINE.value))
        total_count = await db.execute(select(func.count(Node.id)))

        nodes_online = online_count.scalar() or 0
        nodes_total = total_count.scalar() or 0
        db_status = "healthy"
    except Exception as e:
        logger.error("Database health check failed: %s", e)
        nodes_online = 0
        nodes_total = 0
        db_status = "unhealthy"

    redis_status = await _check_redis_health()
    # #15462: a filesystem stat, so it stays cheap enough for a public endpoint
    # polled by monitoring — no thread hop needed.
    frontend_status = frontend_bundle_status()

    # #15462: `not_applicable` (this node serves no UI) is not a fault, so it
    # does not degrade the response — only a bundle that should be servable and
    # is not.
    frontend_ok = frontend_status.startswith(("healthy", "not_applicable"))
    role_errors = manifest_errors()  # #22067
    stores_ok = db_status == redis_status == users["slm_users"] == "healthy"
    healthy = stores_ok and frontend_ok and not role_errors
    return HealthResponse(
        status="healthy" if healthy else "degraded",
        version=VERSION,
        uptime_seconds=time.time() - START_TIME,
        database=db_status,
        redis=redis_status,
        slm_users_database=users["slm_users"],
        autobot_users_database=users["autobot_users"],
        frontend=frontend_status,
        manifests="unhealthy" if role_errors else "healthy",
        manifest_errors=role_errors,
        nodes_online=nodes_online,
        nodes_total=nodes_total,
    )


@router.get("/metrics", response_model=SystemMetrics)
async def system_metrics(
    _: Annotated[dict, Depends(get_current_user)],
) -> SystemMetrics:
    """Get system metrics (authenticated)."""
    return SystemMetrics(
        cpu_percent=psutil.cpu_percent(interval=0.1),
        memory_percent=psutil.virtual_memory().percent,
        disk_percent=psutil.disk_usage("/").percent,
        load_average=list(os.getloadavg()) if hasattr(os, "getloadavg") else [0, 0, 0],
    )


@router.get("/ready")
async def readiness_check(
    db: Annotated[AsyncSession, Depends(get_db)],
) -> dict:
    """Kubernetes-style readiness probe."""
    try:
        await db.execute(select(1))
        return {"status": "ready"}
    except Exception:
        return {"status": "not_ready"}


@router.get("/live")
async def liveness_check() -> dict:
    """Kubernetes-style liveness probe."""
    return {"status": "alive"}


@router.get("/health/playbook-token", include_in_schema=False)
async def playbook_token_check(user: Annotated[dict, Depends(get_current_user)]) -> dict:
    """Whether this SLM accepts the caller (#20248): playbooks ask before they rely on their service token."""
    return {"accepted": True, "service": user.get("service") is True}


@router.get("/health/database")
async def database_health_check() -> dict:
    """The SLM database (#786) and both users databases (#23431); ``degraded`` when nobody can sign in to the SLM."""
    from services.database import db_service

    users = await users_databases_health()
    found = {**await db_service.health_check(), **users}
    if found["status"] == "healthy" and users["slm_users"]["status"] != "healthy":
        found["status"] = "degraded"
    return found


@router.get("/recovery", include_in_schema=False)
async def recovery_page() -> FileResponse:
    """Serve the static recovery page (#15462).

    No auth dependency — this router is mounted ungated in main.py (see the
    "Routers intentionally left open" registry there), and the page must be
    reachable when the SLM frontend build itself is broken. It performs its
    own login against /api/auth/login and calls /api/code-sync/self-update
    with the resulting token, so it needs no session to already exist. See
    `static/recovery.html` for the page itself and
    `docs/developer/ARCHITECTURE_EXCEPTIONS.md` for why it is not wired into
    the i18n runtime.
    """
    return FileResponse(_RECOVERY_PAGE, media_type="text/html")
