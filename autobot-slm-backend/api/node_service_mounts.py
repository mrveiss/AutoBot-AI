# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one place the routers the main backend's SLM client reads are mounted (#23533).

``main.py`` calls :func:`mount_backend_read_routers`, and so does the test that builds the app from the real
routers, so the mounts cannot drift between them. The listing and the role owners take the human-or-agent gate (an
internal key or an admin session); the services router, which holds start/stop/restart, stays on the human gate.
"""

from __future__ import annotations

from collections.abc import Sequence

from fastapi import FastAPI
from fastapi.params import Depends

from api.roles import router as roles_router
from api.services import read_router as services_read_router
from api.services import router as services_router


def mount_backend_read_routers(
    app: FastAPI, human_gate: Sequence[Depends], agent_gate: Sequence[Depends], prefix: str = "/api"
) -> None:
    """Mount the node-service routers: actions on *human_gate*, the key-or-session reads on *agent_gate*."""
    app.include_router(services_router, prefix=prefix, dependencies=list(human_gate))
    app.include_router(services_read_router, prefix=prefix, dependencies=list(agent_gate))
    app.include_router(roles_router, prefix=prefix, dependencies=list(agent_gate))
