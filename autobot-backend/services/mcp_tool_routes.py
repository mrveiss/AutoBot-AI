# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one mapping between an MCP registry tool name and its bridge route (#22474).

A tool's route is ``<bridge>/mcp/<tool name>`` unless :data:`TOOL_ROUTE_NAMES` says otherwise, and takes POST
unless the tool is in :data:`GET_TOOLS`. ``mcp_tool_routes_22474_test`` fails for a registered tool with no
such route, over every bridge.
"""

from __future__ import annotations

from typing import Iterable, Sequence

from autobot_shared.tool_catalogue import DESKTOP_ACTION_TOOLS, FILESYSTEM_BRIDGE_WRITE_TOOLS

#: Tools whose route is not named after them.
TOOL_ROUTE_NAMES: dict[str, str] = {
    "database_query": "query",
    "database_execute": "execute",
    "database_list_tables": "list_tables",
    "database_describe_schema": "describe_schema",
    "database_list_databases": "list_databases",
    "database_statistics": "statistics",
    "git_status": "status",
    "git_branch": "branch",
    "git_log": "log",
    "git_show": "show",
    "git_diff": "diff",
    "git_blame": "blame",
    "http_get": "get",
    "http_head": "head",
    "http_post": "post",
    "http_put": "put",
    "http_patch": "patch",
    "http_delete": "delete",
    "browser_state": "state",
}

#: The filesystem tools that change something.
WRITE_TOOLS = frozenset(FILESYSTEM_BRIDGE_WRITE_TOOLS)

#: The filesystem bridge's refusal of a write outside its writable folders. A fixed text with no path, so
#: a worker passes it on to the model as it is.
WRITE_REFUSAL = (
    "Access denied: files can be written only inside this chat's workspace folder or the temporary folder, "
    "and never in .git or .env files"
)
#: Said in each write tool's description.
WRITE_SCOPE_NOTE = (
    "Writes only inside this chat's workspace folder or the temporary folder. list_allowed_directories names them, "
    "and also folders that can only be read."
)

#: Tools served by a GET route; they take no arguments.
GET_TOOLS = frozenset({"database_list_databases", "list_allowed_directories"})

#: Bridges whose tool routes require an administrator. A call to one is checked against the role the account
#: holds now, and recorded.
ADMIN_GATED_BRIDGES = frozenset(
    {
        "browser_mcp",
        "database_mcp",
        "filesystem_mcp",
        "git_mcp",
        "http_client_mcp",
        "prometheus_mcp",
        "sequential_thinking_mcp",
        "structured_thinking_mcp",
        "vnc_mcp",
    }
)


#: Admin-only bridges a chat may not use (authentication on): the database tools run SQL on stored data, and
#: the browser follows redirects and page scripts past any check of the address it was first given.
CHAT_CLOSED_BRIDGES = frozenset({"database_mcp", "browser_mcp"})

#: Single tools closed the same way: input into a live desktop reaches whatever that desktop reaches.
CHAT_CLOSED_TOOLS = frozenset(DESKTOP_ACTION_TOOLS)

#: Bridges that run in this process only: what limits a chat call is applied by the route's own request.
IN_PROCESS_ONLY_BRIDGES = frozenset({"http_client_mcp"})


def closed_to_chat(bridge: str, tool_name: str) -> bool:
    """Whether a chat may not use *tool_name* of *bridge*, whatever the user's role."""
    return bridge in CHAT_CLOSED_BRIDGES or tool_name in CHAT_CLOSED_TOOLS


def invalid_arguments_text(tool_name: str, locations: Iterable[Sequence[object]]) -> str:
    """What the model is told about refused arguments: the fields at *locations*, never a value."""
    fields = sorted({".".join(str(part) for part in location) or "body" for location in locations})
    return f"invalid arguments for {tool_name}: {', '.join(fields)}"


def run_task_id(tool_name: str) -> str:
    """The ``task_id`` claim of the dispatcher's run token for *tool_name*."""
    return f"mcp:{tool_name}"


def run_agent_id(bridge: str) -> str:
    """The ``agent_id`` claim of the dispatcher's run token for *bridge*."""
    return f"mcp_dispatch:{bridge}"


def tool_endpoint(listing_endpoint: str, tool_name: str) -> str:
    """The route of *tool_name* on the bridge whose tool listing is *listing_endpoint*."""
    return f"{listing_endpoint.replace('/tools', '')}/{TOOL_ROUTE_NAMES.get(tool_name, tool_name)}"
