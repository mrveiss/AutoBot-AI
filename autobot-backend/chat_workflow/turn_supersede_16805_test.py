# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A new message replaces its sender's running turn without losing a message or mixing two turns (#16805).

Redis is replaced in the three places a turn uses it: the cancel bus, the newest-message key and the thread claim
(an in-memory registry shared by the simulated workers). The chat, graph and Redis here also serve
``turn_bounds_16805_test``.
"""

import asyncio
from types import SimpleNamespace
from typing import TypedDict
from unittest.mock import AsyncMock, MagicMock

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

import chat_history
from api import chat_turn
from autobot_shared.coordination.work_claims import ClaimUnavailable
from autobot_shared.eventually import eventually
from chat_workflow import graph as graph_module
from chat_workflow import module_tool_handler, thread_slot, turn_cancel_bus, turn_control, turn_marks
from chat_workflow.approval_messages import runs_command
from chat_workflow.tool_permission_gate import dispatch_bridge_call
from chat_workflow.user_message_store import persist_user_message
from tests.helpers._fake_pubsub_redis import FakeRedis

pytestmark = pytest.mark.usefixtures("turn_redis")


@pytest.fixture
def turn_redis(monkeypatch, fake_turn_claims):
    """The cancel bus, the newest-message key and the thread claim, shared by the simulated workers."""
    import fakeredis.aioredis

    bus, keys = FakeRedis(), fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(turn_cancel_bus, "get_async_redis_client", AsyncMock(return_value=bus))
    monkeypatch.setattr(turn_marks, "get_async_redis_client", AsyncMock(return_value=keys))
    monkeypatch.setattr(graph_module, "delete_thread_checkpoints", AsyncMock())
    return SimpleNamespace(bus=bus, keys=keys, claims=fake_turn_claims)


@pytest.fixture
def chat(monkeypatch):
    """The stored chat: the person's messages and the other entries, in the order written."""
    stored: list = []

    class _History:
        async def load_session(self, _session_id):
            return []

        async def add_message(self, sender, text, **_):
            stored.append(text)

    monkeypatch.setattr(chat_history, "ChatHistoryManager", _History)
    return stored


class Manager:
    _persist_user_message = persist_user_message

    def __init__(self, stored: list):
        self.stored = stored

    async def _persist_workflow_messages(self, _session_id, messages, _responses, **_):
        self.stored.extend(m.content for m in messages)


class StandInGraph:
    """*run* stands for the graph's nodes; ``values`` for the thread's checkpoint."""

    def __init__(self, run=None):
        self.run, self.values, self.runs = run, {}, 0
        self.started = asyncio.Event()

    async def aget_state(self, _config):
        return SimpleNamespace(values=self.values, next=("generate_response",) if self.values else ())

    async def ainvoke(self, graph_input, config):
        self.runs += 1
        self.started.set()
        if self.run is not None:
            await self.run(self, graph_input)
        return {}


async def hang(*_):
    await asyncio.Event().wait()


def send(manager, graph, message, user: str = "bob", session: str = "s") -> SimpleNamespace:
    """A request accepted by the route and its stream consumed, as its own task.

    *message* is the text of a new message; anything that is not a str is a resume's graph input.
    """
    out: list = []
    new = isinstance(message, str)

    async def request():
        await turn_marks.claim_turn(session, {"username": user}, new_message=new)
        graph_input = {"user_message": message} if new else message
        async for item in turn_control.stream_graph_turn(manager, graph, session, graph_input):
            out.append(item)

    return SimpleNamespace(task=asyncio.create_task(request()), out=out)


async def end(*sends):
    await turn_control.cancel_turn("s")
    await asyncio.wait_for(asyncio.gather(*(s.task for s in sends), return_exceptions=True), 5)


@pytest.mark.asyncio
async def test_two_quick_messages_are_both_kept_and_only_the_second_runs_on(chat):
    async def store_and_hang(_graph, graph_input):
        await manager._persist_user_message("s", graph_input["user_message"])
        await hang()

    manager = Manager(chat)
    first_graph, second_graph = StandInGraph(hang), StandInGraph(store_and_hang)  # the first never gets to store
    first = send(manager, first_graph, "one")
    await asyncio.wait_for(first_graph.started.wait(), 5)
    second = send(manager, second_graph, "two")
    await asyncio.wait_for(second_graph.started.wait(), 5)
    await eventually(lambda: "two" in chat)

    assert [m.type for m in first.out] == ["cancelled"]
    assert chat.count("one") == 1 and chat.index("one") < chat.index("two")
    await end(first, second)


@pytest.mark.asyncio
async def test_a_turn_another_worker_does_not_end_in_time_keeps_the_new_one_out(chat, turn_redis, monkeypatch):
    monkeypatch.setattr(thread_slot, "SLOT_WAIT_SECONDS", 0.3)
    monkeypatch.setattr(turn_cancel_bus, "CHAT_TURN_CANCEL_ACK_TIMEOUT_SECONDS", 0.1)
    other_worker = thread_slot.Slot("s")
    await other_worker.take(lambda: False)
    silent = turn_redis.bus.pubsub()
    await silent.subscribe(turn_cancel_bus.CHANNEL_PREFIX + "s")  # listening, never confirms
    graph = StandInGraph()

    request = send(Manager(chat), graph, "again")
    await asyncio.wait_for(request.task, 5)

    assert graph.runs == 0
    assert chat == ["again", turn_control.BUSY_TEXT]
    assert [(m.type, m.content) for m in request.out] == [("error", turn_control.BUSY_TEXT)]
    graph_module.delete_thread_checkpoints.assert_not_awaited()
    await other_worker.release()


@pytest.mark.asyncio
async def test_another_turns_checkpoint_is_neither_stored_nor_dropped(chat):
    async def then_another_takes_the_thread(graph, _input):
        turn_marks.own_turn_id()
        step = {"type": "command_output", "content": "their step", "metadata": {}}
        graph.values = {"turn_id": "theirs", "workflow_messages": [step]}
        await hang()

    graph = StandInGraph(then_another_takes_the_thread)
    request = send(Manager(chat), graph, "mine")
    await eventually(lambda: graph.values != {})
    await end(request)

    assert "their step" not in chat and "mine" in chat
    graph_module.delete_thread_checkpoints.assert_not_awaited()


class _State(TypedDict, total=False):
    user_message: str
    turn_id: str
    workflow_messages: list


@pytest.mark.asyncio
async def test_a_cancel_during_a_write_in_a_compiled_graph_records_it_and_takes_no_further_step(chat):
    started, gate, ran = asyncio.Event(), asyncio.Event(), []

    async def write():
        started.set()
        await gate.wait()
        ran.append("written")
        return {"status": "success"}

    async def begin(state: _State):
        return {"turn_id": turn_marks.own_turn_id(), "workflow_messages": []}

    async def act(state: _State):
        await turn_marks.finish_write(write(), "command touch x")
        ran.append("act went on")
        return {}

    async def after(state: _State):
        ran.append("next node")
        return {}

    builder = StateGraph(_State)
    builder.add_node("begin", begin)
    builder.add_node("act", turn_marks.records_results(act))
    builder.add_node("after", after)
    builder.add_edge(START, "begin")
    builder.add_edge("begin", "act")
    builder.add_edge("act", "after")
    builder.add_edge("after", END)
    graph = builder.compile(checkpointer=InMemorySaver())

    request = send(Manager(chat), graph, "do it")
    await asyncio.wait_for(started.wait(), 5)
    await turn_control.cancel_turn("s", wait=False)
    await asyncio.sleep(0)
    assert not request.task.done()
    gate.set()
    await asyncio.wait_for(request.task, 5)

    assert ran == ["written"]
    assert chat[:2] == ["do it", "Carried out: command touch x (success)"]
    assert chat[-1].startswith("This turn did not finish")
    graph_module.delete_thread_checkpoints.assert_awaited_once_with("s")


@pytest.mark.asyncio
async def test_a_second_cancel_cuts_neither_the_write_nor_the_record(chat):
    gate, record_gate, done = asyncio.Event(), asyncio.Event(), []

    class _SlowRecord(Manager):
        async def _persist_workflow_messages(self, *args, **kwargs):
            done.append("record begun")
            await record_gate.wait()
            await super()._persist_workflow_messages(*args, **kwargs)

    async def write():
        await gate.wait()
        done.append("written")

    async def run(*_):
        await turn_marks.finish_write(write(), "command x")

    graph = StandInGraph(run)
    request = send(_SlowRecord(chat), graph, "go")
    await asyncio.wait_for(graph.started.wait(), 5)
    await turn_control.cancel_turn("s", wait=False)
    await turn_control.cancel_turn("s", wait=False)
    gate.set()
    await eventually(lambda: "record begun" in done)
    await turn_control.cancel_turn("s", wait=False)
    record_gate.set()
    await asyncio.wait_for(request.task, 5)

    assert "written" in done and chat[-1].startswith("This turn did not finish")
    graph_module.delete_thread_checkpoints.assert_awaited_once_with("s")


@pytest.mark.asyncio
async def test_own_scope_leaves_other_users_and_approval_waits_alone(chat, monkeypatch):
    monkeypatch.setattr(chat_turn, "validate_strict_hidden", AsyncMock())
    graph = StandInGraph(hang)
    request = send(Manager(chat), graph, "hers", user="alice")
    await asyncio.wait_for(graph.started.wait(), 5)

    async def cancel_own_as_bob() -> int:
        response = await chat_turn.cancel_chat_turn("s", MagicMock(), current_user={"username": "bob"}, scope="own")
        return response.data.cancelled_turns

    assert await cancel_own_as_bob() == 0, "another user's turn"
    running = turn_control._REGISTRY.turns["s"][0]
    running.user, running.awaiting_approval = "bob", True  # the same turn, now bob's and waiting
    assert await cancel_own_as_bob() == 0, "an approval wait"
    running.awaiting_approval = False
    assert await cancel_own_as_bob() == 1
    await asyncio.wait_for(request.task, 5)


@pytest.mark.asyncio
async def test_a_new_message_waits_for_an_approval_wait_and_says_so(chat, monkeypatch):
    monkeypatch.setattr(thread_slot, "SLOT_WAIT_SECONDS", 0.3)

    async def wait_for_approval(*_):
        turn_marks.mark_turn("awaiting_approval")
        await hang()

    manager = Manager(chat)
    first_graph, second_graph = StandInGraph(wait_for_approval), StandInGraph()
    first = send(manager, first_graph, "risky")
    await asyncio.wait_for(first_graph.started.wait(), 5)
    second = send(manager, second_graph, "and?")
    await asyncio.wait_for(second.task, 5)

    assert second_graph.runs == 0 and not first.task.done()
    assert "and?" in chat and turn_control.BUSY_TEXT in chat
    await end(first)


@pytest.mark.parametrize("fault", ["down", "hanging"])
@pytest.mark.asyncio
async def test_a_turn_runs_without_the_claim_registry_and_is_claimed_once_it_answers(
    chat, turn_redis, monkeypatch, fault
):
    down = [True]

    async def try_acquire(scope, **kwargs):
        if not down:
            return await turn_redis.claims.try_acquire(scope, **kwargs)
        if fault == "down":
            raise ClaimUnavailable("down")
        await hang()

    monkeypatch.setattr(thread_slot, "try_acquire", try_acquire)
    monkeypatch.setattr(thread_slot, "REDIS_CALL_SECONDS", 0.05)
    monkeypatch.setattr(thread_slot, "SLOT_TTL_SECONDS", 0.06)
    graph = StandInGraph(hang)
    request = send(Manager(chat), graph, "hi")

    await asyncio.wait_for(graph.started.wait(), 5)
    assert not turn_redis.claims
    down.clear()
    await eventually(lambda: bool(turn_redis.claims))
    assert not request.task.done()
    await end(request)


@pytest.mark.asyncio
async def test_past_the_write_limit_the_turn_ends_but_the_thread_stays_closed(chat, turn_redis, monkeypatch):
    monkeypatch.setattr(turn_marks, "WRITE_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(thread_slot, "SLOT_WAIT_SECONDS", 0.3)
    gate = asyncio.Event()

    async def write():
        await gate.wait()
        return {"return_code": 0}

    async def run(*_):
        await turn_marks.finish_write(write(), "command sleep")

    manager, graph, next_graph = Manager(chat), StandInGraph(run), StandInGraph()
    first = send(manager, graph, "slow")
    await asyncio.wait_for(graph.started.wait(), 5)
    await turn_control.cancel_turn("s", wait=False)
    await asyncio.wait_for(first.task, 5)

    assert (first.out[0].type, first.out[0].content) == ("system", turn_control.STILL_RUNNING_TEXT)
    assert turn_redis.claims, "the thread is still claimed"
    await asyncio.wait_for(send(manager, next_graph, "next").task, 5)
    assert next_graph.runs == 0 and turn_control.BUSY_TEXT in chat

    gate.set()
    await eventually(lambda: not turn_redis.claims)
    assert "Finished after the turn stopped waiting. Carried out: command sleep (exit code 0)" in chat


@pytest.mark.asyncio
async def test_a_held_command_whose_card_was_never_built_is_withdrawn(chat):
    service = SimpleNamespace(approve_command=AsyncMock())
    handler = SimpleNamespace(terminal_tool=SimpleNamespace(agent_terminal_service=service))
    queued = asyncio.Event()

    async def execute(_handler, _session_id, _command):
        queued.set()
        return {"status": "pending_approval", "session_id": "term-1"}

    async def run(*_):
        await runs_command(execute)(handler, "s", "rm x")
        await hang()

    request = send(Manager(chat), StandInGraph(run), "remove x")
    await asyncio.wait_for(queued.wait(), 5)
    await end(request)

    kwargs = service.approve_command.await_args.kwargs
    assert kwargs["session_id"] == "term-1" and kwargs["approved"] is False


@pytest.mark.asyncio
async def test_the_fallback_path_keeps_a_message_it_had_not_stored(chat):
    started = asyncio.Event()

    class _Legacy(Manager):
        async def _process_message_stream_legacy(self, *_):
            started.set()
            await hang()
            yield

    async def consume():
        async for _ in turn_control.stream_legacy_turn(_Legacy(chat), "s", "old path", {}):
            pass

    task = asyncio.create_task(consume())
    await asyncio.wait_for(started.wait(), 5)
    await turn_control.cancel_turn("s")
    await asyncio.wait_for(task, 5)

    assert chat[0] == "old path" and chat.count("old path") == 1
    assert chat[-1].startswith("This turn did not finish")
    graph_module.delete_thread_checkpoints.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_cancel_during_a_module_tool_lets_its_write_finish(monkeypatch):
    started, gate = asyncio.Event(), asyncio.Event()
    written: list = []

    async def dispatch(tool_name, params, company_id, user_id):
        started.set()
        await gate.wait()
        written.append(tool_name)
        return {"entity_type": "item"}

    monkeypatch.setattr(module_tool_handler.connections, "require", lambda _name: dispatch)
    task = asyncio.create_task(module_tool_handler._run_module_tool("create_item", {}, "c", "u", []))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    await asyncio.sleep(0)
    gate.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert written == ["create_item"]


@pytest.mark.asyncio
async def test_a_cancel_during_an_mcp_bridge_call_lets_it_finish():
    started, gate = asyncio.Event(), asyncio.Event()
    written: list = []

    class Dispatcher:
        async def dispatch(self, tool_name, arguments, **_kwargs):
            started.set()
            await gate.wait()
            written.append(tool_name)
            return {"success": True}

    task = asyncio.create_task(dispatch_bridge_call(Dispatcher(), "write_note", {}, "user", None, "s", {}))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    await asyncio.sleep(0)
    gate.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert written == ["write_note"]
