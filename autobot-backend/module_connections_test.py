# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The base works without Company OS and Codebase Analytics, and its guards refuse (#23842)."""

import textwrap
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import module_connections
from autobot_shared.ai_lines import SCOPE_COMPANY, LineScope
from autobot_shared.plugin_sdk.connection_points import ConnectionPointUnavailable
from autobot_shared.tool_catalogue import valid_approval_categories
from module_connections import connections
from tests.helpers._fresh_interpreter import run_fresh

POINTS = sorted(value for name, value in vars(module_connections).items() if name.isupper() and isinstance(value, str))
BROKEN = {point: "llc.no_such_module:nothing" for point in POINTS}


@pytest.fixture(params=["not installed", "installed but broken"])
def no_provider(request, monkeypatch):
    """Both ways a module can be missing; a guard must refuse in each."""
    monkeypatch.setattr(connections, "_targets", {} if request.param == "not installed" else dict(BROKEN))
    monkeypatch.setattr(connections, "_unreadable", False)
    return request.param


def test_every_point_is_filled_while_the_modules_are_installed() -> None:
    assert [point for point in POINTS if connections.provider(point) is None] == []


def test_the_installed_providers_are_the_modules_own_objects() -> None:
    from llc import agent_tools
    from llc.services.authz import is_company_member

    assert connections.require(module_connections.CHAT_TOOL_SCHEMAS) is agent_tools.LLC_TOOL_SCHEMAS
    assert connections.require(module_connections.CHAT_TOOL_DISPATCH) is agent_tools.dispatch_llc_tool
    assert connections.require(module_connections.COMPANY_MEMBER_CHECK) is is_company_member


@pytest.mark.asyncio
async def test_approval_stays_fully_gated_without_any_module(no_provider) -> None:
    from chat_workflow import approval_baseline

    with patch("services.slm_policy.get_slm_client", return_value=None):
        assert await approval_baseline.baseline_approval_categories() == sorted(valid_approval_categories())


@pytest.mark.asyncio
async def test_a_module_tool_is_unknown_without_its_module(no_provider) -> None:
    from chat_workflow.tool_dispatch_guards import is_registered_tool, module_tool_schemas

    registry = MagicMock(has_tool=AsyncMock(return_value=False))
    with patch("services.mcp_dispatch.get_mcp_dispatcher", return_value=registry):
        assert not await is_registered_tool("create_task", ())
    assert module_tool_schemas() == {}


@pytest.mark.asyncio
async def test_nobody_is_a_company_member_without_a_provider(no_provider) -> None:
    from security import session_company

    with patch("auth_middleware.get_auth_middleware", return_value=MagicMock(enable_auth=True)):
        assert not await session_company.may_act_in_company(uuid.uuid4(), {"user_id": str(uuid.uuid4())})


@pytest.mark.asyncio
async def test_successors_are_never_guessed(no_provider) -> None:
    from autobot_shared.user_management.user_service_errors import SessionReassignError
    from user_management.services import session_successor

    if no_provider == "not installed":
        assert await session_successor.member_companies(MagicMock(), uuid.uuid4()) == []
        with patch.object(session_successor, "admin_fallback", AsyncMock(return_value=None)):
            with pytest.raises(SessionReassignError):  # no admin either: the sessions keep their owner
                await session_successor.plan_handovers(MagicMock(), uuid.uuid4(), [("s", None)])
    else:
        with pytest.raises(SessionReassignError):
            await session_successor.member_companies(MagicMock(), uuid.uuid4())


@pytest.mark.asyncio
async def test_goal_chain_and_code_source_are_withheld(no_provider) -> None:
    from chat_workflow import tiered_context_sources
    from knowledge.graph_bucket_visibility import Viewer, _may_read_source

    assert not await tiered_context_sources._authorisation_still_holds(str(uuid.uuid4()), "user")
    assert await tiered_context_sources._query_goal_ancestry(str(uuid.uuid4()), "company") is None
    assert not await _may_read_source("source", Viewer("user", None, ()))


@pytest.mark.asyncio
async def test_an_ai_line_that_cannot_be_read_fails_closed(no_provider) -> None:
    from services import ai_line_enforcement

    scope = LineScope(SCOPE_COMPANY, uuid.uuid4())
    assert await ai_line_enforcement._stored(scope, "tool") == (None, True)


@pytest.mark.asyncio
async def test_a_pause_that_cannot_run_is_not_reported_done(no_provider) -> None:
    from security.enterprise.threat_detection.response_actions import pause_flooding_agent

    threat = MagicMock(raw_event={"details": {"company_id": "c", "agent_id": "a"}})
    with pytest.raises(ConnectionPointUnavailable):
        await pause_flooding_agent(threat)


# A fresh interpreter, so nothing imported earlier hides a dependency. The finder makes both modules
# unimportable; "absent" also removes their declarations, "broken" leaves them in place. Sockets are
# refused: loading and these steps must need no service.
_LOAD_AND_ANSWER = textwrap.dedent("""
    import asyncio
    import importlib.abc
    import socket
    import sys

    def _no_network(*args, **kwargs):
        raise OSError("this test opens no connection")

    socket.socket.connect = _no_network

    BLOCKED = ("llc", "api.codebase_analytics")

    class _Block(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path=None, target=None):
            if any(name == pkg or name.startswith(pkg + ".") for pkg in BLOCKED):
                raise ModuleNotFoundError(f"No module named {name!r}", name=name)
            return None

    sys.meta_path.insert(0, _Block())

    import module_connections

    if STATE == "absent":
        module_connections.connections._targets = {}

    import api.chat
    import api.knowledge
    import chat_workflow.manager
    from api.knowledge_graph_sections import _fold_codebases
    from chat_workflow.llm_handler import LLMHandlerMixin
    from chat_workflow.tool_handler import module_tool_schemas
    from knowledge.graph_bucket_visibility import Viewer, _may_read_source
    from knowledge.graph_buckets import section_for

    async def answer():
        assert LLMHandlerMixin._get_llc_tool_prompt() == ""
        assert module_tool_schemas() == {}
        assert section_for("autobot_code_graph").key == "code"
        assert section_for("company_abc").key == "company"
        assert not await _may_read_source("source", Viewer("user", None, ()))
        built = {"nodes": [], "edges": [], "sections": []}
        await _fold_codebases(built, type("Body", (), {"offset": 0})(), {}, Viewer("user", None, ()))
        assert built["nodes"] == []

    asyncio.run(answer())
    print("LOADED", sorted(m for m in sys.modules if m.split(".")[0] == "llc"))
    """)


@pytest.mark.parametrize("state", ["absent", "broken"])
def test_chat_and_knowledge_load_and_answer_without_the_modules(state) -> None:
    result = run_fresh(f"STATE = {state!r}\n{_LOAD_AND_ANSWER}", timeout=240)

    assert result.returncode == 0, result.stderr[-4000:]
    assert "LOADED []" in result.stdout
