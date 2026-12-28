# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The JSON body an in-process MCP bridge tool route takes (#18122).

``MCPDispatcher`` posted ``{"arguments": ...}`` to every bridge, but only the Redis bridge declares that
shape. The other routes declare the arguments as the body itself, so a chat tool call answered 422, or lost
every argument where the body is a free dict or all its fields are optional.
"""

from typing import Any, Dict

#: Bridges whose routes declare an ``arguments`` field. ``mcp_bridge_body_18122_test`` checks every route.
WRAPPED_BODY_BRIDGES = frozenset({"redis_mcp"})


def bridge_body(bridge: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """The request body for a tool call to *bridge*. Either way the route receives *arguments* unchanged."""
    if bridge in WRAPPED_BODY_BRIDGES:
        return {"arguments": arguments}
    return dict(arguments or {})
