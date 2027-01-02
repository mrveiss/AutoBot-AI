# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The backend's connection points: what the base asks an installed module for (#23842).

A module fills a point from the ``provides`` of its own ``plugin.json``; see
``autobot_shared.plugin_sdk.connection_points``. The points and their contracts are in
``autobot_shared.plugin_sdk.point_catalog``. This file names no module.
"""

from pathlib import Path

from autobot_shared.plugin_sdk.connection_points import ConnectionPoints
from autobot_shared.plugin_sdk.point_catalog import (
    CHAT_GOAL_SERVICE,
    CHAT_MEMBERSHIP_SERVICE,
    CHAT_TOOL_DISPATCH,
    CHAT_TOOL_ERROR,
    CHAT_TOOL_PROMPT,
    CHAT_TOOL_SCHEMAS,
    CHAT_WORK_ITEM_SERVICE,
    COMPANY_AI_LINE,
    COMPANY_MEMBER_CHECK,
    COMPANY_MEMBER_COMPANIES,
    COMPANY_SUCCESSOR,
    KNOWLEDGE_CODE_COUNT,
    KNOWLEDGE_CODE_NODES,
    KNOWLEDGE_ORGANIZATION_WRITE,
    KNOWLEDGE_SOURCE_ACCESS,
    ORGANIZATION_DELETION,
    SECURITY_AGENT_CONTROLS,
    SECURITY_AGENT_NOT_FOUND,
)

__all__ = [
    "CHAT_GOAL_SERVICE",
    "CHAT_MEMBERSHIP_SERVICE",
    "CHAT_TOOL_DISPATCH",
    "CHAT_TOOL_ERROR",
    "CHAT_TOOL_PROMPT",
    "CHAT_TOOL_SCHEMAS",
    "CHAT_WORK_ITEM_SERVICE",
    "COMPANY_AI_LINE",
    "COMPANY_MEMBER_CHECK",
    "COMPANY_MEMBER_COMPANIES",
    "COMPANY_SUCCESSOR",
    "KNOWLEDGE_CODE_COUNT",
    "KNOWLEDGE_CODE_NODES",
    "KNOWLEDGE_ORGANIZATION_WRITE",
    "KNOWLEDGE_SOURCE_ACCESS",
    "ORGANIZATION_DELETION",
    "SECURITY_AGENT_CONTROLS",
    "SECURITY_AGENT_NOT_FOUND",
    "connections",
]

connections = ConnectionPoints(Path(__file__).resolve().parent)
