# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A chat turn looks up and saves past questions as its own verified user and company (#23822)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from autobot_shared.ai_lines import VERIFIED_COMPANY_KEY, VERIFIED_USER_KEY
from chat_workflow import graph as graph_module
from chat_workflow import stop_hook
from chat_workflow import trajectory_context as tc
from chat_workflow.live_entry_uses_planner_20846_test import _drive, _manager
from chat_workflow.manager import ChatWorkflowManager
from chat_workflow.session_role import apply_auth_role
from chat_workflow.turn_identity import EPHEMERAL_TURN_KEY
from eval.live_turn import run_context
from memory.trajectory_store import TrajectoryStore

pytestmark = pytest.mark.asyncio

_ALICE, _BOB, _ORG = "user-alice", "user-bob", "org-one"
_QUESTION = "how do I rotate the log files"


class _Collection:
    """The collection the real store reads and writes, with its ``where`` filter honoured."""

    def __init__(self):
        self.rows: list = []
        self.queries: list = []

    async def add(self, ids, documents, metadatas):
        self.rows.extend(zip(ids, documents, metadatas))

    async def query(self, where, **_kwargs):
        self.queries.append(where)
        wanted = [pair for condition in where.get("$and", [where]) for pair in condition.items()]
        rows = [row for row in self.rows if all(row[2].get(key) == value for key, value in wanted)]
        columns = [list(column) for column in zip(*rows)] or [[], [], []]
        return {
            "ids": [columns[0]],
            "documents": [columns[1]],
            "metadatas": [columns[2]],
            "distances": [[0.1] * len(rows)],
        }


@pytest.fixture
def collection(monkeypatch):
    """The real trajectory store over an in-memory collection; the judge and the Celery tasks are stubbed."""
    store = TrajectoryStore()
    store._collection = _Collection()
    judge = MagicMock()
    judge.evaluate_task_outcome = AsyncMock(return_value=SimpleNamespace(overall_score=0.9))
    monkeypatch.setattr("memory.trajectory_store.get_trajectory_store", AsyncMock(return_value=store))
    monkeypatch.setattr("judges.task_outcome_judge.TaskOutcomeJudge", MagicMock(return_value=judge))
    monkeypatch.setattr("autobot_shared.ssot_config.SELF_IMPROVEMENT_ENABLED", True)
    monkeypatch.setattr(tc, "TRAJECTORY_CONTEXT_ENABLED", True)
    monkeypatch.setattr(tc, "_RETRIEVE_TIMEOUT_S", 5.0)
    monkeypatch.setattr(stop_hook, "write_verbatim_task", MagicMock(), raising=False)
    monkeypatch.setattr(stop_hook, "extract_facts_task", MagicMock(), raising=False)
    return store._collection


def _signed_in(user_id: str, company_id: str = _ORG) -> dict:
    """The context of a signed-in turn whose request body names no identity."""
    return apply_auth_role({}, "user", {"user_id": user_id, "org_id": company_id})


def _prompting_manager(before_lookup) -> ChatWorkflowManager:
    """A manager whose prompt preparation is real; *before_lookup* is awaited between the stamp and the lookup."""

    async def system_prompt(*_args):
        await before_lookup()
        return "SYSTEM"

    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    manager.knowledge_service = None
    manager._register_user_message_in_history = MagicMock()
    manager._select_turn_model = MagicMock(return_value="m")
    manager._resolve_ollama_endpoint = AsyncMock(return_value="http://test")
    manager._build_system_prompt = system_prompt
    manager._build_conversation_context = MagicMock(return_value="")
    manager._fire_pre_compact_hook = AsyncMock()
    return manager


async def _prompts(manager, session, *contexts) -> list:
    """Run one prompt preparation per context, all at once, and return the prompts."""
    keep = AsyncMock(side_effect=lambda prompt, *_args: prompt)
    with (
        patch("chat_workflow.manager.decide_lightweight_mode", AsyncMock(return_value=False)),
        patch("chat_workflow.manager.apply_attachments", AsyncMock()),
        patch("chat_workflow.llm_handler.note_chat_turn_endpoint", AsyncMock()),
        patch("chat_workflow.llm_handler.prompt_summary", AsyncMock(return_value="")),
        patch("chat_workflow.llm_handler._emit_before_prompt_build", AsyncMock()),
        patch("chat_workflow.llm_handler._emit_prompt_hooks", keep),
    ):
        turns = [manager._prepare_llm_workflow_params(session, _QUESTION, context) for context in contexts]
        return [params["prompt"] for params in await asyncio.gather(*turns)]


def _session() -> SimpleNamespace:
    return SimpleNamespace(session_id="shared", metadata={}, conversation_history=[])


async def _past(collection, user_id: str, task: str, company_id: str = _ORG) -> None:
    meta = {"user_id": user_id, "tenant_id": company_id, "outcome": "success", "reward": 0.9}
    await collection.add([f"t-{user_id}"], [task], [meta])


def _older_path_manager(answer_error=None) -> ChatWorkflowManager:
    """A manager that runs the older path for real around a stubbed model loop."""

    async def intents(*_args):
        yield False

    async def loop(_ctx):
        yield (["answer"], [], answer_error)

    manager = ChatWorkflowManager.__new__(ChatWorkflowManager)
    manager.knowledge_service = None
    manager._initialize_chat_session = AsyncMock(return_value=(_session(), "term", False))
    manager._persist_user_message = AsyncMock()
    manager._process_special_intents = intents
    manager._prepare_llm_workflow_params = AsyncMock(return_value={"prompt": "p"})
    ctx = SimpleNamespace(selected_model="m", rag_citations=[], used_knowledge=False, execution_history=[])
    manager._create_llm_iteration_context = MagicMock(return_value=ctx)
    manager._execute_llm_continuation_loop = loop
    manager._persist_turn = AsyncMock(return_value=None)
    return manager


async def _older_turn(manager, context: dict) -> None:
    """One older-path turn, then wait for whatever it left running."""
    with patch("chat_workflow.manager.take_notices", AsyncMock(return_value=[])):
        [_ async for _ in manager._process_message_stream_legacy("shared", _QUESTION, context)]
    await asyncio.gather(*(task for task in asyncio.all_tasks() if task is not asyncio.current_task()))


async def test_two_users_at_once_in_one_session_each_look_up_only_their_own(collection):
    await _past(collection, _ALICE, "alice restarted the web node")
    await _past(collection, _BOB, "bob pruned the old backups")
    both_stamped = asyncio.Barrier(2)
    manager, session = _prompting_manager(both_stamped.wait), _session()

    alice, bob = await _prompts(manager, session, _signed_in(_ALICE), _signed_in(_BOB))

    assert "alice restarted" in alice and "bob pruned" not in alice
    assert "bob pruned" in bob and "alice restarted" not in bob
    hooked = [call.kwargs["user_id"] for call in manager._fire_pre_compact_hook.call_args_list]
    assert sorted(hooked) == [_ALICE, _BOB]


async def test_a_saved_question_is_found_by_the_same_users_next_turn(collection):
    await _older_turn(_older_path_manager(), _signed_in(_ALICE))

    (prompt,) = await _prompts(_prompting_manager(AsyncMock()), _session(), _signed_in(_ALICE))

    assert _QUESTION in prompt.split("**Current user message:**")[0]
    assert collection.rows[0][2]["user_id"] == _ALICE


async def test_the_tenant_of_the_save_and_the_lookup_is_the_verified_company(collection):
    await _older_turn(_older_path_manager(), _signed_in(_ALICE))
    await _prompts(_prompting_manager(AsyncMock()), _session(), _signed_in(_ALICE))

    assert collection.rows[0][2]["tenant_id"] == _ORG
    assert {"tenant_id": _ORG} in collection.queries[-1]["$and"]


@pytest.mark.parametrize("error,runs", [(None, 1), ("failed", 0)], ids=["completed", "failed"])
async def test_the_older_path_runs_the_stop_hook_once_and_only_for_a_completed_turn(error, runs):
    manager = _older_path_manager(error)
    manager._fire_stop_hook = AsyncMock()

    await _older_turn(manager, _signed_in(_ALICE))

    assert manager._fire_stop_hook.await_count == runs


async def test_a_turn_through_the_chat_graph_runs_the_stop_hook_exactly_once():
    manager = _manager()
    manager._apply_session_role = AsyncMock(return_value=_signed_in(_ALICE))
    manager._persist_turn = AsyncMock(return_value=None)  # the borrowed fake session has no cache to write
    manager._process_message_stream_legacy = MagicMock(side_effect=AssertionError("the graph path fell back"))

    with patch("chat_workflow.plan_runner.planner_enabled", return_value=False):
        await _drive(manager, gate_on=True)

    manager._fire_stop_hook.assert_called_once()
    _session_id, _message, response, user_id, _turn, company_id = manager._fire_stop_hook.call_args.args
    assert "answer" in response
    assert (user_id, company_id) == (_ALICE, _ORG)


def _persisting_manager() -> SimpleNamespace:
    return SimpleNamespace(
        get_or_create_session=AsyncMock(return_value=_session()),
        _persist_turn=AsyncMock(return_value=None),
        _persist_workflow_messages=AsyncMock(),
        _fire_stop_hook=AsyncMock(),
    )


@pytest.mark.parametrize("error,runs", [(None, 1), ("failed", 0)], ids=["completed", "failed"])
async def test_the_graph_saves_under_who_asked_not_who_resumed_and_never_a_failed_turn(error, runs):
    """A resume overlays the context with whoever answered; ``turn_asker`` still names who began the turn."""
    manager = _persisting_manager()
    began = await graph_module.initialize_session(
        {"session_id": "shared", "user_message": _QUESTION, "context": _signed_in(_ALICE)},
        {"configurable": {"manager": AsyncMock(_initialize_chat_session=AsyncMock(return_value=(None, "t", False)))}},
    )
    state = {
        "session_id": "shared",
        "user_message": _QUESTION,
        "all_llm_responses": ["answer"],
        "turn_asker": began["turn_asker"],
        "context": _signed_in(_BOB, "org-two"),
        "error": error,
    }

    with patch("chat_workflow.llm_handler._emit_loop_complete", AsyncMock()):
        await graph_module.persist_conversation(state, {"configurable": {"manager": manager}})

    assert manager._fire_stop_hook.call_count == runs
    if runs:
        args = manager._fire_stop_hook.call_args.args
        assert (args[3], args[5]) == (_ALICE, _ORG)
    assert began["turn_asker"] == {VERIFIED_USER_KEY: _ALICE, VERIFIED_COMPANY_KEY: _ORG}


async def test_the_graph_knowledge_search_reads_as_this_turns_user():
    """The shared session holds another turn's identity; the search must not use it."""
    seen: dict = {}

    async def search(**kwargs):
        seen.update(kwargs)
        return ""

    other = SimpleNamespace(kb_principal=lambda: "another turn's principal")
    manager = SimpleNamespace(rag_service=object(), get_or_create_session=AsyncMock(return_value=other))
    rag = SimpleNamespace(enable_agentic_search=True, rewrite_enabled=False, max_search_iterations=1)
    state = {"session_id": "shared", "user_message": _QUESTION, "context": _signed_in(_ALICE)}

    with (
        patch("services.rag_config.get_rag_config", return_value=rag),
        patch("knowledge.search_components.agentic_search.knowledge_search_tool", search),
        patch("chat_workflow.agentic_rag_hooks.emit_after_rag_results", AsyncMock(return_value="")),
        patch("chat_workflow.agentic_rag_hooks.notify_kb_search", AsyncMock()),
    ):
        await graph_module.perform_knowledge_search(state, {"configurable": {"manager": manager}})

    assert seen["principal"].user_id == _ALICE


async def test_an_eval_turn_is_not_saved_on_either_path():
    """The live eval drives the real graph on a throwaway session and leaves nothing behind."""
    older, graph = _older_path_manager(), _persisting_manager()
    older._fire_stop_hook = AsyncMock()
    state = {"session_id": "eval", "user_message": _QUESTION, "context": run_context("m")}
    state["turn_asker"] = graph_module.asker_state(state)["turn_asker"]

    await _older_turn(older, run_context("m"))
    with patch("chat_workflow.llm_handler._emit_loop_complete", AsyncMock()):
        await graph_module.persist_conversation(state, {"configurable": {"manager": graph}})

    older._fire_stop_hook.assert_not_called()
    graph._fire_stop_hook.assert_not_called()


async def test_the_graph_path_saves_no_echoed_internal_prompt():
    """The older path filters each reply before saving; the graph path's replies arrive here unfiltered."""
    manager = _persisting_manager()
    echo = "**ORIGINAL USER REQUEST (analyze this to determine what's needed):**"
    state = {"session_id": "shared", "user_message": _QUESTION, "all_llm_responses": [f"{echo} rotate them weekly"]}
    state["turn_asker"] = {VERIFIED_USER_KEY: _ALICE, VERIFIED_COMPANY_KEY: _ORG}

    with patch("chat_workflow.llm_handler._emit_loop_complete", AsyncMock()):
        await graph_module.persist_conversation(state, {"configurable": {"manager": manager}})

    assert manager._fire_stop_hook.call_args.args[2] == "rotate them weekly"


async def test_a_request_cannot_mark_its_own_turn_as_leaving_nothing_behind():
    body = {EPHEMERAL_TURN_KEY: True}

    assert EPHEMERAL_TURN_KEY not in apply_auth_role(body, "user", {"user_id": _ALICE, "org_id": _ORG})
    assert EPHEMERAL_TURN_KEY not in apply_auth_role(body, None, {})
    assert apply_auth_role(run_context("m"), None)[EPHEMERAL_TURN_KEY] is True  # the eval passes no scope


async def test_a_turn_paused_before_askers_were_recorded_is_not_saved():
    manager = _persisting_manager()
    state = {"session_id": "shared", "user_message": _QUESTION, "all_llm_responses": ["answer"]}

    with patch("chat_workflow.llm_handler._emit_loop_complete", AsyncMock()):
        await graph_module.persist_conversation(state, {"configurable": {"manager": manager}})

    manager._persist_turn.assert_awaited_once()
    manager._fire_stop_hook.assert_not_called()


async def _pause(_state) -> dict:
    interrupt("approve?")
    return {}


async def test_who_asked_survives_an_interrupt_and_resume_through_a_checkpointer():
    builder = StateGraph(graph_module.ChatState)
    builder.add_node("initialize_session", graph_module.initialize_session)
    builder.add_node("pause", _pause)
    builder.add_node("persist_conversation", graph_module.persist_conversation)
    builder.add_edge(START, "initialize_session")
    builder.add_edge("initialize_session", "pause")
    builder.add_edge("pause", "persist_conversation")
    builder.add_edge("persist_conversation", END)
    compiled = builder.compile(checkpointer=MemorySaver())
    manager = _persisting_manager()
    manager._initialize_chat_session = AsyncMock(return_value=(None, "t", False))
    manager._persist_user_message = AsyncMock()
    config = {"configurable": {"thread_id": "shared", "manager": manager}}
    asked = {"session_id": "shared", "user_message": _QUESTION, "context": _signed_in(_ALICE)}

    with patch("chat_workflow.llm_handler._emit_loop_complete", AsyncMock()):
        await compiled.ainvoke(asked, config)
        manager._fire_stop_hook.assert_not_called()  # paused
        await compiled.ainvoke(Command(resume="yes", update={"context": _signed_in(_BOB, "org-two")}), config)

    args = manager._fire_stop_hook.call_args.args
    assert (args[3], args[5]) == (_ALICE, _ORG)
