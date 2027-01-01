# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The base works without Company OS and Codebase Analytics, and its guards refuse (#23842)."""

import json
import textwrap
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import module_connections
from autobot_shared.ai_lines import SCOPE_COMPANY, VERIFIED_COMPANY_KEY, VERIFIED_USER_KEY, LineScope
from autobot_shared.plugin_sdk.connection_points import DECLARATION_FILE, ConnectionPointUnavailable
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


def test_the_shipped_declaration_files_are_valid_and_complete() -> None:
    root = Path(module_connections.__file__).resolve().parent
    declared: list[str] = []
    for package in ("llc", "api/codebase_analytics"):
        declared += json.loads((root / package / DECLARATION_FILE).read_text(encoding="utf-8"))

    assert sorted(declared) == POINTS  # each point is offered once; the test above resolves every one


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


async def _dispatch(tool_name: str, scope_key: str):
    """One call at the chat dispatch seam: None when it runs, else the error message the model gets."""
    from chat_workflow.tool_dispatch_guards import enforce_ai_line

    async def _no_learned_rule(resolution, *args, **kwargs):
        return resolution

    ctx = SimpleNamespace(context={scope_key: str(uuid.uuid4())}, session_id="s")
    with (
        patch("services.slm_policy.get_slm_client", return_value=None),
        patch("services.ai_line_enforcement.lift_by_learned_rule", _no_learned_rule),
        patch("services.ai_line_enforcement.audit_log", AsyncMock()),
    ):
        return await enforce_ai_line({"name": tool_name, "params": {}}, ctx, [])


@pytest.mark.asyncio
async def test_without_company_os_a_person_reads_and_answers_and_writes_wait(monkeypatch) -> None:
    monkeypatch.setattr(connections, "_targets", {})
    monkeypatch.setattr(connections, "_unreadable", False)

    assert await _dispatch("respond", VERIFIED_USER_KEY) is None
    assert await _dispatch("command_manual", VERIFIED_USER_KEY) is None
    assert (await _dispatch("write_file", VERIFIED_USER_KEY)).metadata["needs_approval"] is True
    assert (await _dispatch("command_manual", VERIFIED_COMPANY_KEY)).metadata["line"] == "never"


@pytest.mark.asyncio
async def test_a_broken_line_store_refuses_a_persons_calls(monkeypatch) -> None:
    monkeypatch.setattr(connections, "_targets", dict(BROKEN))
    monkeypatch.setattr(connections, "_unreadable", False)

    for tool_name in ("respond", "command_manual", "write_file"):
        refused = await _dispatch(tool_name, VERIFIED_USER_KEY)
        assert (refused.metadata["line"], refused.metadata["needs_approval"]) == ("never", False)


@pytest.mark.asyncio
async def test_a_pause_that_cannot_run_is_not_reported_done(no_provider) -> None:
    from security.enterprise.threat_detection.response_actions import pause_flooding_agent

    threat = MagicMock(raw_event={"details": {"company_id": "c", "agent_id": "a"}})
    with pytest.raises(ConnectionPointUnavailable):
        await pause_flooding_agent(threat)


def _write_only_under(tmp_path, monkeypatch) -> None:
    """Point the fresh interpreter's data, logs and home at *tmp_path*; it inherits this environment."""
    for name in ("AUTOBOT_DATA_DIR", "AUTOBOT_LOGS_DIR", "HOME"):
        monkeypatch.setenv(name, str(tmp_path))


# A fresh interpreter, so nothing imported earlier hides a dependency. The finder makes both modules
# unimportable; "absent" also removes their declarations, "broken" leaves them in place. Sockets are
# refused: loading and these steps must need no service.
_BLOCK_THE_MODULES = textwrap.dedent("""
    import asyncio
    import importlib.abc
    import os
    import socket
    import sys
    from pathlib import Path

    from testkit.isolated_child import redirect_child_data_roots

    # Before any application module loads: both kinds of data root, then the folder that relative paths
    # ("data/chats") start from. The import roots are absolute, so imports still work.
    redirect_child_data_roots(Path(os.environ["AUTOBOT_DATA_DIR"]))
    os.chdir(os.environ["AUTOBOT_DATA_DIR"])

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
    """)

_LOAD_AND_ANSWER = textwrap.dedent("""
    if STATE == "absent":
        module_connections.connections._targets = {}

    import api.chat
    import api.knowledge
    import chat_workflow.manager
    import uuid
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

    async def query_knowledge():
        # one query through the search endpoint and the real KnowledgeBase.search, over a fake store
        import knowledge
        from api import knowledge_search
        from knowledge.ownership import KnowledgeOwnership
        from knowledge.search import SearchMixin

        class FakeStore(SearchMixin):
            vector_store = object()
            ownership_manager = KnowledgeOwnership(None)  # the real read check; a system fact needs no index

            def ensure_initialized(self):
                pass

            def redis_ready(self):
                return False

            async def get_stats(self):
                return {"total_facts": 1}

            async def basic_vector_search(self, query, top_k, filters=None):
                metadata = {"fact_id": "f1", "visibility": "system"}
                return [{"content": "the stored fact", "metadata": metadata, "score": 0.9}]

        store = FakeStore()

        async def the_store(*args, **kwargs):
            return store

        knowledge_search.get_or_create_knowledge_base = the_store
        knowledge.get_knowledge_base = the_store  # the vector engine asks for the knowledge base itself

        request = knowledge_search.SearchRequest(query="stored fact")
        user = {"user_id": str(uuid.uuid4()), "username": "someone", "role": "user"}
        found = await knowledge_search.search(request, type("Req", (), {"app": None})(), user)
        print("FOUND", found)
        assert "the stored fact" in str(found)

    asyncio.run(answer())
    asyncio.run(query_knowledge())
    print("LOADED", sorted(m for m in sys.modules if m.split(".")[0] == "llc"))
    """)


@pytest.mark.parametrize("state", ["absent", "broken"])
def test_chat_and_knowledge_load_and_answer_without_the_modules(state, tmp_path, monkeypatch) -> None:
    _write_only_under(tmp_path, monkeypatch)

    result = run_fresh(f"STATE = {state!r}\n{_BLOCK_THE_MODULES}{_LOAD_AND_ANSWER}", timeout=240)

    assert result.returncode == 0, result.stderr[-4000:]
    assert "LOADED []" in result.stdout


# One turn of the real chat graph, with the model replaced. It asks for a read tool, then answers.
_ONE_TURN = textwrap.dedent("""
    import asyncio
    import json
    import uuid

    module_connections.connections._targets = {}  # not installed
    import autobot_shared.http_client as http_module

    CALL = "<TOOL_CALL name=%s params='%s'>read the manual</TOOL_CALL>"
    REPLIES = [CALL % ('"command_manual"', json.dumps({"command": "ls"})), "All done: the system was read."]
    ASKED = []

    class Content:
        def __init__(self, text):
            self.lines = [json.dumps({"response": text, "done": False}), json.dumps({"response": "", "done": True})]

        async def __aiter__(self):
            for line in self.lines:
                yield f"{line}\\n".encode("utf-8")

    class Response:
        status = 200
        headers = {}

        def __init__(self, text):
            self.content = Content(text)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def release(self):
            pass

    class Model:
        async def post(self, url, json=None, **kwargs):
            if not url.endswith("/api/generate"):
                return Response("")
            ASKED.append(url)
            return Response(REPLIES[min(len(ASKED), len(REPLIES)) - 1])

        async def decrement_active(self):
            pass

    http_module.get_http_client = lambda: Model()

    from services import llm_provider_switch

    llm_provider_switch._SHARED = llm_provider_switch.LocalSwitchStore()  # no switch set; it lives in Redis (#23730)

    from langgraph.checkpoint.memory import MemorySaver

    from autobot_shared.ai_lines import VERIFIED_USER_KEY
    from chat_workflow import graph
    from chat_workflow.manager import ChatWorkflowManager

    async def show(message):  # the graph awaits what it streams (#23269)
        print(message)

    async def turn():
        compiled = graph.build_chat_graph().compile(checkpointer=MemorySaver())
        config = {"configurable": {"thread_id": "t", "manager": ChatWorkflowManager(), "stream_callback": show}}
        state = {
            "session_id": str(uuid.uuid4()),
            "user_message": "what system is this?",
            "workflow_messages": [],
            "context": {VERIFIED_USER_KEY: str(uuid.uuid4())},
        }
        return await compiled.ainvoke(state, config)

    final = asyncio.run(turn())
    result = {
        "error": final.get("error"),
        "tools": [(step.get("tool"), step.get("status")) for step in final.get("execution_history", [])],
        "replies": final.get("all_llm_responses"),
        "loaded": sorted(m for m in sys.modules if m.split(".")[0] == "llc"),
    }
    print("RESULT " + json.dumps(result))
    """)


def test_chat_answers_and_runs_a_read_tool_without_the_modules(tmp_path, monkeypatch) -> None:
    _write_only_under(tmp_path, monkeypatch)

    result = run_fresh(f"{_BLOCK_THE_MODULES}{_ONE_TURN}", timeout=300)

    assert result.returncode == 0, result.stderr[-4000:]
    answer = json.loads(result.stdout.rsplit("RESULT ", 1)[1].splitlines()[0])
    assert answer["error"] is None and answer["loaded"] == []
    assert answer["tools"] == [["command_manual", "success"]]
    assert answer["replies"][-1].endswith("All done: the system was read.")
