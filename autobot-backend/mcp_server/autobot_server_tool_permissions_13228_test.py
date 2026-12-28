# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every tool the external MCP server offers is in the shared permission table (#13228)."""

from autobot_shared.auth.mcp_bridge_scan import external_server_tools
from autobot_shared.auth.mcp_tool_permissions import required_permission
from mcp_server.autobot_server import AutoBotMCPServer


def test_every_server_tool_has_a_permission():
    undeclared = sorted(name for name in AutoBotMCPServer.TOOLS if required_permission(name) is None)

    assert not undeclared


def test_the_source_scan_reads_the_same_tools_the_server_offers():
    """The required check scans source text; it must not fall behind the real list."""
    assert external_server_tools() == set(AutoBotMCPServer.TOOLS)
