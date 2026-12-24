# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The chat message for an MCP bridge call that asked for approval (Issue #2622)."""

from typing import Any

from async_chat_workflow import WorkflowMessage
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: A bridge refused a call the AI line had already let through, so there is no approval card to answer: the call
#: either ran on line 1 with no person's yes, or took a route that does not carry one (#23347). It must not say
#: "answer the approval card".
NOT_RUN_NOT_AVAILABLE = (
    "It was not run: this tool is not available on this route unless a person approved this exact call, "
    "and no approval applies to it."
)


def build_mcp_approval_message(
    tool_name: str,
    bridge: str,
    raw_result: dict,
    execution_results: list[dict[str, Any]],
) -> WorkflowMessage:
    """Build a WorkflowMessage for MCP bridge approval requests (Issue #2622)."""
    approval_msg = raw_result.get("message", "This operation requires approval.")
    execution_results.append(
        {
            "tool": tool_name,
            "bridge": bridge,
            "result": approval_msg,
            "status": "approval_required",
        }
    )
    logger.info(
        "[Issue #2622] MCP approval required: tool=%s bridge=%s",
        tool_name,
        bridge,
    )
    return WorkflowMessage(
        type="tool_result",
        # #23347: the model is never told to set an approval flag; the person's yes is a server-side grant.
        content=f"[{bridge}] **Approval required:** {approval_msg}\n{NOT_RUN_NOT_AVAILABLE}",
        metadata={
            "tool_name": tool_name,
            "bridge": bridge,
            "mcp_dispatch": True,
            "approval_required": True,
        },
    )
