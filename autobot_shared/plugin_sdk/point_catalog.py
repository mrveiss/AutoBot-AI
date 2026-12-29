# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The connection points there are, one contract each (#23844). Points are named here, never packages.

The module points are filled by a package's ``provides`` in ``plugin.json``. The model provider, chat tool and
event points are the registries that already exist, described as points; no store is added for them.
"""

from __future__ import annotations

import inspect
from typing import Any

from ..file_types_contract import file_type_refusal
from .contracts import (
    Contract,
    Unfilled,
    class_with,
    exception_type,
    function,
    mapping_of_schemas,
    members,
    text,
)
from .hooks import HOOK_REGISTRY, Hook
from .route_registry import route_refusal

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

#: A file type: several packages may declare it, and a plugin may register one (#23845).
KNOWLEDGE_FILE_TYPE = "knowledge.file_type"

#: Points over the registries that already exist.
MODEL_PROVIDER = "model.provider"
CHAT_TOOL = "chat.tool"
EVENT_HOOK = "event.hook"
#: ``(method, path, handler)`` for a route the manifest declares (#18015); unfilled, the path answers 404.
HTTP_ROUTES = "http.routes"

#: Events that have a signature and no caller: a callback on one of them never runs.
NOT_FIRED_HOOKS = frozenset(
    {
        "on_config_change",
        "on_tool_error",
        "on_message_sent",
        "on_kb_document_added",
        "on_kb_document_removed",
        "on_workflow_start",
        "on_workflow_complete",
        "on_workflow_error",
    }
)

#: The registry of the points a manifest's ``provides`` fills.
PACKAGE_POINTS = "autobot_shared.plugin_sdk.connection_points:ConnectionPoints"
_PROVIDERS = "llm_shared.provider_registry:ProviderRegistry"
_TOOLS = "autobot_shared.tool_sdk.registry:ToolSDKRegistry"
_HOOKS = "autobot_shared.plugin_sdk.hooks:HookRegistry"
_ROUTES = "autobot_shared.plugin_sdk.route_registry:RouteRegistry"


def _tool(value: Any) -> str | None:
    """A ``BaseTool`` subclass: named and described metadata, and an async ``execute``."""
    metadata = getattr(value, "metadata", None)
    if not (getattr(metadata, "name", None) and getattr(metadata, "description", None)):
        return "has no metadata with a name and a description"
    return members(coroutines=("execute",))(value)


def _subscription(value: Any) -> str | None:
    """``(hook name, callback)``; a hook nothing fires is not a subscription that works."""
    if not (isinstance(value, tuple) and len(value) == 2 and callable(value[1])):
        return "is not a (hook name, callback) pair"
    hook = value[0]
    if hook not in HOOK_REGISTRY:
        return f"names the unknown hook {hook!r}"
    if hook in NOT_FIRED_HOOKS:
        return f"names {hook!r}, which is not fired"
    return None if hook == Hook.CUSTOM.value else _callback_fault(hook, value[1])


def _callback_fault(hook: str, callback: Any) -> str | None:
    """A callback that cannot take what the hook passes fails on every call, and the call only logs it."""
    params = HOOK_REGISTRY[hook].params
    try:
        inspect.signature(callback).bind(**dict.fromkeys(params))
    except TypeError:
        return f"has a callback for {hook!r} that does not accept ({', '.join(params)})"
    except ValueError:  # no signature to read: a builtin
        return None
    return None


def _module_point(point: str, unfilled: Unfilled, check: Any, note: str = "") -> Contract:
    return Contract(point=point, registry=PACKAGE_POINTS, unfilled=unfilled, check=check, note=note)


_REFUSE, _EMPTY = Unfilled.REFUSE, Unfilled.EMPTY

_ALL = (
    _module_point(CHAT_TOOL_SCHEMAS, _EMPTY, mapping_of_schemas),
    _module_point(CHAT_TOOL_PROMPT, _EMPTY, text),
    _module_point(CHAT_TOOL_DISPATCH, _REFUSE, function(4)),
    _module_point(CHAT_TOOL_ERROR, _EMPTY, exception_type),
    _module_point(CHAT_MEMBERSHIP_SERVICE, _REFUSE, class_with("is_member")),
    _module_point(CHAT_WORK_ITEM_SERVICE, _EMPTY, function(0, coroutine=False)),
    _module_point(CHAT_GOAL_SERVICE, _EMPTY, class_with("get_goal_ancestry_for_work_item")),
    _module_point(COMPANY_MEMBER_CHECK, _REFUSE, function(3)),
    _module_point(COMPANY_MEMBER_COMPANIES, _EMPTY, function(2), "refuses when declared and not loadable"),
    _module_point(COMPANY_SUCCESSOR, _REFUSE, function(3)),
    _module_point(COMPANY_AI_LINE, _EMPTY, function(3), "fails closed when declared and not loadable"),
    _module_point(SECURITY_AGENT_CONTROLS, _REFUSE, class_with("auto_pause_agent")),
    _module_point(SECURITY_AGENT_NOT_FOUND, _REFUSE, exception_type),
    _module_point(ORGANIZATION_DELETION, _EMPTY, function(3), "refuses when declared and not loadable"),
    _module_point(KNOWLEDGE_SOURCE_ACCESS, _REFUSE, function(2)),
    _module_point(KNOWLEDGE_CODE_COUNT, _EMPTY, function(2)),
    _module_point(KNOWLEDGE_CODE_NODES, _EMPTY, function(2)),
    _module_point(KNOWLEDGE_ORGANIZATION_WRITE, _REFUSE, function(2)),
    Contract(
        point=KNOWLEDGE_FILE_TYPE,
        registry="file_type_registry:FileTypeRegistry",
        unfilled=_REFUSE,
        check=file_type_refusal,
        many=True,
    ),
    Contract(
        point=MODEL_PROVIDER,
        registry=_PROVIDERS,
        unfilled=_REFUSE,
        check=members(
            coroutines=("chat_completion", "is_available", "list_models"),
            methods=("stream_completion", "get_stats"),
        ),
    ),
    Contract(point=CHAT_TOOL, registry=_TOOLS, unfilled=_EMPTY, check=_tool, note="chat does not read it (#22304)"),
    Contract(
        point=EVENT_HOOK,
        registry=_HOOKS,
        unfilled=_EMPTY,
        check=_subscription,
        note=f"not fired: {', '.join(sorted(NOT_FIRED_HOOKS))}",
    ),
    Contract(point=HTTP_ROUTES, registry=_ROUTES, unfilled=_EMPTY, check=route_refusal),
)

CONTRACTS: dict[str, Contract] = {contract.point: contract for contract in _ALL}
