# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""External MCP server tools merged into the dispatcher's tool cache (#11542), split out of ``mcp_dispatch``."""

from __future__ import annotations

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


async def merge_external_tools(cache: dict[str, dict]) -> None:
    """Merge admin-configured external MCP server tools into the cache (#11542).

    Every entry declares Permission.MCP_EXTERNAL as its required_permission,
    so _would_deny() and dispatch()'s canonical-RBAC gate cover these
    exactly like a governed internal bridge's tools — no bypass, no
    second enforcement path. Independent failure domain from the
    internal registry fetch above: an external-bridge outage (store
    down, every server unreachable) merges zero tools and never raises,
    so it can never block internal tools from loading.

    The internal names already in the cache are passed as reserved
    (#16458 review): without this, an external server advertising a
    built-in tool's name would silently overwrite that entry below,
    so calls meant for the internal tool would route to the external
    server instead — same name, wrong owner, no error anywhere.
    """
    from autobot_shared.auth.permissions import Permission
    from services.mcp_external_bridge import get_mcp_external_bridge

    internal_names = frozenset(cache)
    try:
        tools = await get_mcp_external_bridge().list_tools(reserved_names=internal_names)
    except Exception as exc:
        logger.warning("MCPDispatcher: external MCP tool discovery failed: %s", exc)
        return

    for tool in tools:
        if tool.name in internal_names:
            # Defence in depth: the bridge is told these names are
            # reserved and prefixes on collision (services.mcp_aggregation),
            # but a bridge that somehow still returns a bare, colliding
            # name must not silently take over the internal entry either.
            logger.warning(
                "MCPDispatcher: external tool %r collides with an internal tool name -- skipped, " "not merged",
                tool.name,
            )
            continue
        cache[tool.name] = {
            "name": tool.name,
            "description": tool.description,
            "input_schema": tool.input_schema.model_dump(exclude_none=True),
            "bridge": "external",
            "endpoint": "",
            "required_permission": Permission.MCP_EXTERNAL.value,
        }
