# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The tool listings the MCP registry reads with the internal service key (#22474, #16333).

Only each bridge's ``GET /mcp/tools`` is named here, through :func:`auth_service_opt_in.service_opt_in`. No
route that runs a tool is: a tool call is made for a user, and the key never stands in for one.
"""

from __future__ import annotations

import importlib
from typing import Iterable

from auth_service_opt_in import service_opt_in
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: The caller named on every admission's audit row.
REGISTRY_CALLER = "mcp-tool-registry"


def open_listings(module_paths: Iterable[str]) -> None:
    """Name the registry as an internal caller of each bridge module's ``GET /mcp/tools`` route."""
    for module_path in module_paths:
        try:
            routes = importlib.import_module(module_path).router.routes
        except Exception as exc:  # noqa: BLE001 - one broken bridge must not take the registry down
            logger.warning("MCP listing of %s is not open to the registry: %s", module_path, type(exc).__name__)
            continue
        for route in routes:
            if route.path.endswith("/mcp/tools") and "GET" in getattr(route, "methods", ()):
                service_opt_in(REGISTRY_CALLER)(route.endpoint)
