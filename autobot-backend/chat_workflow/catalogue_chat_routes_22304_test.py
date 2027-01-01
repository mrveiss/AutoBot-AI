# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every tool a prompt names has a chat route (#22304).

The names come from the catalogue's runnable list (``tools.tool_records``) and from the prompts chat itself
loads. The routes come from ``_builtin_route`` with the ``ToolRegistry`` dispatch behind it, the branches of
``_dispatch_tool_call``, and the MCP bridges' own tool listings. A module's tools are not covered here.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import re
import textwrap

import pytest

from api.mcp_registry import _BRIDGE_MODULE_REGISTRY
from chat_workflow import limits
from chat_workflow.catalogue_tool_handlers import REGISTRY_CHAT_TOOL_NAMES
from chat_workflow.manager import ChatWorkflowManager
from chat_workflow.tool_handler import _UNIFORM_BUILTIN_TOOLS, ToolHandlerMixin
from intent_classifier import TOPIC_PROMPT_MAP
from prompt_manager import get_prompt
from services.mcp_tool_routes import closed_to_chat
from tools import tool_records
from tools.tool_registry import ToolRegistry

#: The key ``LLMHandlerMixin._get_system_prompt`` loads; ``get_prompt`` raises when there is no such file.
_CHAT_SYSTEM_PROMPT = "chat.system_prompt_simple"
_CALL = re.compile(r'<TOOL_CALL\s+name="(\w+)"')
_REMINDER_LINE = re.compile(r"^- (\w+):", re.MULTILINE)


def _catalogued() -> set[str]:
    """The catalogue's runnable tools: the prompt list, the shell, and the spill reader whether or not it is on."""
    return {*tool_records.prompt_tool_names(), tool_records.CHAT_SHELL_TOOL[0], tool_records.SPILL_READ_TOOL[0]}


async def _mcp_tool_names() -> set[str]:
    """The tools a chat may reach on the MCP bridges, from each bridge's listing route."""
    names: set[str] = set()
    admin = {"role": "admin", "auth_method": "jwt"}
    for module_path, bridge, _, _ in _BRIDGE_MODULE_REGISTRY:
        routes = importlib.import_module(module_path).router.routes
        [listing] = [r.endpoint for r in routes if r.path.endswith("/mcp/tools") and "GET" in r.methods]
        takes_user = "current_user" in inspect.signature(listing).parameters
        listed = await listing(**({"current_user": admin} if takes_user else {}))
        for tool in listed["tools"] if isinstance(listed, dict) else listed:
            name = tool["name"] if isinstance(tool, dict) else tool.name
            if not closed_to_chat(bridge, name):
                names.add(name)
    return names


def _has_builtin_route(name: str) -> bool:
    """Whether ``_builtin_route`` has a row for *name*; a catalogue dispatch needs its registry handler too."""
    if name not in _UNIFORM_BUILTIN_TOOLS:
        return False
    # Building the handler's async generator runs nothing; a member without a row raises here.
    ToolHandlerMixin()._builtin_route(name, {"name": name, "params": {}}, "s", "t", "e", "m", [], [])
    if name in REGISTRY_CHAT_TOOL_NAMES:
        return ToolRegistry()._get_tool_handler(name.replace("_", "")) is not None
    return True


def _named_by_chat_prompts() -> set[str]:
    """Every tool name the prompts chat loads tell the model to call."""
    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    # The continuation instructions, and the tool-name reminder a run of invalid calls adds to them.
    continuation = manager._get_continuation_instructions("request", 1, limits.INVALID_CALL_LIMIT)
    reminded = _REMINDER_LINE.findall(manager._build_tools_reminder(limits.INVALID_CALL_LIMIT))
    system = get_prompt(_CHAT_SYSTEM_PROMPT)
    topics = [get_prompt(key) for key in TOPIC_PROMPT_MAP.values()]
    assert _CALL.findall(system) and _CALL.findall(continuation) and reminded
    return {name for text in (system, continuation, *topics) for name in _CALL.findall(text)} | set(reminded)


def _branch_names() -> set[str]:
    """The names ``_dispatch_tool_call`` handles in a branch of its own (``tool_name == "..."``)."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(ToolHandlerMixin._dispatch_tool_call)))
    return {
        right.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "tool_name"
        for right in node.comparators
        if isinstance(right, ast.Constant)
    }


async def _unrouted(names: set[str]) -> set[str]:
    routed = await _mcp_tool_names() | _branch_names()
    return {name for name in names if name not in routed and not _has_builtin_route(name)}


@pytest.mark.asyncio
async def test_every_runnable_catalogue_tool_has_a_chat_route() -> None:
    assert _catalogued()
    missing = await _unrouted(_catalogued())
    assert not missing, f"listed with no chat route (route it, or declare in_chat=False): {sorted(missing)}"


@pytest.mark.asyncio
async def test_every_tool_the_chat_prompts_name_has_a_chat_route() -> None:
    missing = await _unrouted(_named_by_chat_prompts())
    assert not missing, f"named by a chat prompt with no chat route: {sorted(missing)}"


@pytest.mark.asyncio
async def test_a_tool_listed_without_a_route_is_caught(monkeypatch) -> None:
    """List every catalogued tool again: the ones declared ``in_chat=False`` for want of a route show up."""
    held_back = tool_records._view("_NOT_IN_CHAT")
    monkeypatch.setattr(tool_records, "_NOT_IN_CHAT", frozenset())

    missing = await _unrouted(_catalogued())

    assert missing and missing <= held_back
