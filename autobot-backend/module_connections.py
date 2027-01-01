# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The backend's connection points: what the base asks an installed module for (#23842).

A module fills a point from its own ``connection_points.json``; see
``autobot_shared.plugin_sdk.connection_points``. This file names points, never modules.
"""

from pathlib import Path

from autobot_shared.plugin_sdk.connection_points import ConnectionPoints

connections = ConnectionPoints(Path(__file__).resolve().parent)

#: Chat tools: ``{name: JSON schema}``, the system-prompt text, ``async (name, params, company_id, user_id)``
#: and the exception class that dispatch raises for a refusal the model may read.
CHAT_TOOL_SCHEMAS = "chat.tool_schemas"
CHAT_TOOL_PROMPT = "chat.tool_prompt"
CHAT_TOOL_DISPATCH = "chat.tool_dispatch"
CHAT_TOOL_ERROR = "chat.tool_error"
#: The goal chain of the work item a chat session is bound to.
CHAT_MEMBERSHIP_SERVICE = "chat.membership_service"
CHAT_WORK_ITEM_SERVICE = "chat.work_item_service"
CHAT_GOAL_SERVICE = "chat.goal_service"
#: Companies: membership check, a user's companies in join order, a successor, and the stored AI line.
COMPANY_MEMBER_CHECK = "company.member_check"
COMPANY_MEMBER_COMPANIES = "company.member_companies"
COMPANY_SUCCESSOR = "company.successor"
COMPANY_AI_LINE = "company.ai_line"
#: Pausing the agent a threat names, and the exception that says the company has no such agent.
SECURITY_AGENT_CONTROLS = "security.agent_controls"
SECURITY_AGENT_NOT_FOUND = "security.agent_not_found"
#: ``async (session, org_id, actor_user_id)`` before an organization is deleted, in the same transaction. It raises
#: ``OrganizationDeletionRefusedError`` to forbid it.
ORGANIZATION_DELETION = "organization.deletion"
#: Who may read a code source, and the per-codebase nodes of the knowledge graph.
KNOWLEDGE_SOURCE_ACCESS = "knowledge.source_access"
KNOWLEDGE_CODE_COUNT = "knowledge.graph_code_count"
KNOWLEDGE_CODE_NODES = "knowledge.graph_code_nodes"
#: ``async (the caller's organization id, the named one)``: whether the caller may add knowledge for the named one.
KNOWLEDGE_ORGANIZATION_WRITE = "knowledge.organization_write"
#: ``async (file_path, language)``: the answer of the voice transcription skill, for the caller in ``skills.caller``.
SKILL_TRANSCRIBE_FILE = "skill.transcribe_file"
