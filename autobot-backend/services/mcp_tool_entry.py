# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One MCP registry tool entry, split out of ``api/mcp_registry.py`` (#315, #13228)."""

from __future__ import annotations

from typing import List

from autobot_shared.tool_catalogue import FILE_TEXT_TOOLS
from services.mcp_tool_routes import tool_endpoint


def build_tool_entry(
    tool: dict, bridge_name: str, bridge_desc: str, endpoint: str, features: List[str], *, built_in: bool = False
) -> dict:
    """Build a tool entry with bridge info. (Issue #315 - extracted)

    #13228: attaches ``required_permission`` here because this is the single
    point every tool crosses on both consumer paths — ``MCPDispatcher.dispatch``
    and ``get_tool_definitions`` both read the cache this populates, so one
    declaration governs execution and advertisement alike.

    ``None`` means the tool is undeclared. Stage 1 only recorded that value;
    stage 3 (#14523) is what acts on it — ``PermissionEnforcementExtension``
    refuses a ``None`` ``tool_permission`` and ``MCPDispatcher.dispatch``/
    ``get_tool_definitions`` both deny/hide a tool this resolves to ``None``
    for, via the same canonical check.

    ``returns_file_text`` (#23752) is the tool's declaration that its result is text read out of files or git. It
    comes from the catalogue and never from *tool*, which a bridge's listing wrote, and holds only for a *built_in*
    bridge: a package that registers a bridge of the same name does not inherit it.
    """
    from autobot_shared.auth.mcp_tool_permissions import required_permission  # noqa: PLC0415

    permission = required_permission(tool["name"], bridge_name)
    return {
        "name": tool["name"],
        "description": tool["description"],
        "input_schema": tool["input_schema"],
        "bridge": bridge_name,
        "required_permission": permission.value if permission else None,
        "returns_file_text": built_in and tool["name"] in FILE_TEXT_TOOLS.get(bridge_name, ()),
        "bridge_description": bridge_desc,
        "endpoint": tool_endpoint(endpoint, tool["name"]),
        "features": features,
    }
