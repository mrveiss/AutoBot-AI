# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An answer to an approval or a stall question in chat names the request it answers."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from api.chat_streaming import resume_decision
from autobot_shared.coordination import work_claims
from chat_workflow import approval_binding, attachment_context, graph, stall_escalation, stall_pending, turn_control
from chat_workflow.approval_binding import new_plan_id
from services import ai_line_enforcement

pytestmark = pytest.mark.asyncio

CFG = {"configurable": {"thread_id": "s1", "stream_callback": None, "manager": MagicMock()}}


@pytest.fixture
def chat(monkeypatch):
    """The real graph around ``request_approval``; ``chat.hold(command)`` is one turn of the chat waiting on a card."""
    seen: list = []
    failures: list = []  # a test puts one here to stop a run partway through its tools

    async def generate(state, config: RunnableConfig):
        return {"error": "end of test"}

    async def execute(state, config: RunnableConfig):
        seen.append(state["approval_decision"])
        if failures:
            raise failures.pop()
        return {"should_continue": False, "tool_calls": []}

    async def persist(state, config: RunnableConfig):
        return {}

    monkeypatch.setattr(graph, "generate_response", generate)
    monkeypatch.setattr(graph, "execute_tools", execute)
    monkeypatch.setattr(graph, "persist_conversation", persist)
    compiled = graph.build_chat_graph().compile(checkpointer=MemorySaver())
    monkeypatch.setattr(graph, "get_compiled_graph", AsyncMock(return_value=compiled))
    return _Chat(compiled, seen, failures)


class _Chat:
    def __init__(self, compiled, seen, failures):
        self.compiled, self.seen, self.failures = compiled, seen, failures

    async def hold(self, command: str, plan_id: str = "") -> str:
        """One turn planning *command* and pausing for approval; returns the id of its card."""
        held = {"name": "execute_command", "params": {"command": command}, "needs_approval": True}
        state = {"session_id": "s1", "terminal_session_id": "t1", "context": {}, "workflow_messages": []}
        planned = {**state, "tool_calls": [held], "approval_plan_id": plan_id or f"{new_plan_id()}-{command}"}
        await self.compiled.aupdate_state(CFG, planned, as_node="generate_response")
        await self.compiled.ainvoke(None, CFG)
        card = (await stall_pending.read_pause(MagicMock(), "s1")).interrupts[0]
        assert card["metadata"]["card_id"] == card["id"]
        return card["id"]

    async def resume(self, body: dict) -> None:
        await self.compiled.ainvoke(Command(resume=resume_decision(body, "s1")), CFG)


@pytest.mark.parametrize("named", ["older card", "no card"])
async def test_an_answer_that_does_not_name_the_waiting_card_is_refused_and_the_card_stays(chat, named):
    older = await chat.hold("touch a")
    waiting = await chat.hold("touch b")
    assert older != waiting
    body = {"approved": True, **({"card_id": older} if named == "older card" else {})}

    with pytest.raises(HTTPException) as refused:
        await stall_pending.check_resume_binding(MagicMock(), "s1", body)

    assert (refused.value.status_code, refused.value.detail) == (409, stall_pending.NOT_WAITING)
    assert chat.seen == []
    answer = {"approved": True, "card_id": waiting}
    await stall_pending.check_resume_binding(MagicMock(), "s1", answer)  # still answerable
    await chat.resume(answer)
    assert chat.seen[0]["approved"] is True and len(chat.seen[0]["bound"]) == 1


@pytest.mark.parametrize("named", [{"card_id": "approval-other"}, {}], ids=["another", "none"])
async def test_the_graph_takes_a_yes_only_for_its_own_card(chat, named):
    """The route's check and the resume are two steps: the card can change between them."""
    await chat.hold("touch b")

    await chat.resume({"approved": True, **named})

    (stored,) = chat.seen
    assert (stored["approved"], stored["bound"], stored["flag_seen"]) == (False, [], [])


@pytest.mark.parametrize(
    ("named", "goes_on"), [("q1", True), ("q0", False), (None, False)], ids=["own", "other", "none"]
)
async def test_the_stall_question_takes_only_an_answer_that_names_it(named, goes_on):
    state = {"session_id": "s1", "stall_question": {"question_id": "q1"}, "workflow_messages": []}
    body = {"answer": "go on", **({"question_id": named} if named else {})}

    with patch.object(stall_escalation, "interrupt", return_value=resume_decision(body, "s1")):
        with patch.object(stall_escalation, "_bus_publish_event", AsyncMock()):
            update = await stall_escalation.ask_human(state, CFG)

    assert update["should_continue"] is goes_on


async def test_the_card_id_is_the_same_under_another_fingerprint_key(chat, monkeypatch):
    """A restart or another worker may draw another key: the yes to the card shown still counts."""
    card = await chat.hold("touch a")
    monkeypatch.setattr(ai_line_enforcement, "_fingerprint_key", lambda: b"another process")

    await chat.resume({"approved": True, "card_id": card})

    assert chat.seen[0]["approved"] is True


async def test_a_card_raised_before_plan_ids_were_prefixed_is_still_answerable(chat, monkeypatch):
    with monkeypatch.context() as before:
        before.setattr(approval_binding, "card_id", lambda state, shown: "approval-old-style")
        card = await chat.hold("touch a", plan_id="0f3c")
    body = {"approved": True, "card_id": card}

    await stall_pending.check_resume_binding(MagicMock(), "s1", body)
    await chat.resume(body)

    assert (chat.seen[0]["approved"], chat.seen[0]["card_id"]) == (True, "approval-old-style")


async def test_a_card_stored_without_its_card_id_gets_it_and_no_second_card(chat):
    card = await chat.hold("touch a")
    old = {"id": f"approval-{card}", "type": stall_pending.APPROVAL_TYPE, "metadata": {"command": "touch a"}}
    request = MagicMock()

    messages = await stall_pending.with_pending_question(request, "s1", [old])

    assert [m["id"] for m in messages] == [old["id"]]
    assert messages[0]["metadata"] == {"command": "touch a", "card_id": card}


# --- a run that stopped partway, continued by answering again (#21939) ---


async def _stopped_partway(chat, approved: bool) -> str:
    """A card answered, then the run failing in its tools; returns the card's id."""
    card = await chat.hold("touch a")
    chat.failures.append(RuntimeError("worker lost"))
    with pytest.raises(RuntimeError):
        await chat.resume({"approved": approved, "card_id": card})
    assert (await stall_pending.read_pause(MagicMock(), "s1")).unfinished
    return card


@pytest.mark.parametrize("approved", [True, False], ids=["yes", "no"])
async def test_the_same_answer_to_the_decided_card_continues_the_run_under_the_stored_decision(chat, approved):
    card = await _stopped_partway(chat, approved)
    body = {"approved": approved, "card_id": card}

    await stall_pending.check_resume_binding(MagicMock(), "s1", body)
    with patch("chat_workflow.attachment_floor.stamp_attachment_floor", AsyncMock(side_effect=lambda c, _sid: c)):
        command = await attachment_context.resume_command(chat.compiled, "s1", resume_decision(body, "s1"), False)
    await chat.compiled.ainvoke(command, CFG)

    assert command.resume is None  # nothing for a later card to take as its answer
    assert len(chat.seen) == 2 and chat.seen[1] == chat.seen[0]
    assert chat.seen[1]["approved"] is approved


@pytest.mark.parametrize(
    ("first", "body"),
    [
        (True, {"approved": False}),
        (False, {"approved": True}),
        (True, {"approved": True, "card_id": "approval-other"}),
        (True, {"approved": True, "card_id": ""}),
    ],
    ids=["no-after-yes", "yes-after-no", "another-card", "no-card"],
)
async def test_any_other_answer_to_a_run_that_stopped_partway_is_refused(chat, first, body):
    card = await _stopped_partway(chat, first)

    with pytest.raises(HTTPException) as refused:
        await stall_pending.check_resume_binding(MagicMock(), "s1", {"card_id": card, **body})

    assert (refused.value.status_code, refused.value.detail) == (409, stall_pending.NOT_WAITING)


@pytest.mark.parametrize("change", [{"approved": False}, {"card_id": "approval-other"}], ids=["no", "another"])
async def test_an_unfinished_run_is_not_continued_by_another_answer(chat, change):
    """The route's check and the resume are two steps: the stored decision can change between them."""
    card = await _stopped_partway(chat, True)
    decision = resume_decision({"approved": True, "card_id": card, **change}, "s1")

    with patch("chat_workflow.attachment_floor.stamp_attachment_floor", AsyncMock(side_effect=lambda c, _sid: c)):
        with pytest.raises(RuntimeError, match=stall_pending.NOT_WAITING_CODE):
            await attachment_context.resume_command(chat.compiled, "s1", decision, False)

    assert len(chat.seen) == 1


# --- one answer at a time ---

ANSWER = {"approved": True, "card_id": "approval-1"}


@pytest.fixture
def claims(monkeypatch):
    """The real claim registry over an in-memory Redis, with one card waiting."""
    fakeredis_async = pytest.importorskip("fakeredis.aioredis")
    fakeredis = pytest.importorskip("fakeredis")
    client = fakeredis_async.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    monkeypatch.setattr(work_claims, "get_async_redis_client", AsyncMock(return_value=client))
    card = {"type": stall_pending.APPROVAL_TYPE, "id": "approval-1"}
    monkeypatch.setattr(stall_pending, "read_pause", AsyncMock(return_value=stall_pending.Pause([card], ())))


async def _click(stream_body):
    async def _open():
        return stream_body()

    return await stall_pending.guarded_resume("s1", ANSWER, MagicMock(), _open)


async def _next_card():
    yield "next card"


async def _assert_free():
    assert [item async for item in await _click(_next_card)] == ["next card"]


async def test_a_second_click_is_refused_until_the_first_stream_ends(claims):
    first = await _click(_next_card)

    with pytest.raises(HTTPException) as second:
        await _click(_next_card)

    assert second.value.status_code == 409
    assert [item async for item in first] == ["next card"]
    await _assert_free()  # the next card of the same turn can be answered


async def test_the_claim_is_renewed_while_the_stream_runs(claims, monkeypatch):
    renewed = asyncio.Event()
    real = stall_pending.renew

    async def recording(*args, **kwargs):
        held = await real(*args, **kwargs)
        assert held
        renewed.set()
        return held

    monkeypatch.setattr(stall_pending, "_RENEW_EVERY_S", 0.001)
    monkeypatch.setattr(stall_pending, "renew", recording)
    stream = await _click(_next_card)
    await anext(stream)

    await asyncio.wait_for(renewed.wait(), 5)
    await stream.aclose()

    await _assert_free()


async def test_the_claim_is_not_renewed_for_longer_than_a_turn_may_run(monkeypatch):
    renew = AsyncMock(return_value=True)
    monkeypatch.setattr(stall_pending, "renew", renew)
    monkeypatch.setattr(stall_pending, "_RENEW_EVERY_S", 0.001)
    monkeypatch.setattr(turn_control, "CHAT_TURN_TIMEOUT_SECONDS", 0.003)

    await asyncio.wait_for(stall_pending._keep_renewing("chat", "task"), 5)

    assert renew.await_count == 3


async def test_a_failed_release_does_not_fail_the_answer(claims, monkeypatch):
    monkeypatch.setattr(stall_pending, "release_scope", AsyncMock(side_effect=ConnectionError("gone")))

    async for _item in await _click(_next_card):
        pass


async def test_a_chat_id_with_characters_a_scope_refuses_can_be_answered(claims):
    task = await stall_pending.acquire_answer_lock("0f9f0b1c-4a1e-4c55-9d0a-2b9a6f1c7e10-imported copy:2")

    await stall_pending.release_answer_lock("0f9f0b1c-4a1e-4c55-9d0a-2b9a6f1c7e10-imported copy:2", task)


async def test_the_claim_ends_when_the_stream_is_closed_early(claims):
    stream = await _click(_next_card)
    await anext(stream)
    await stream.aclose()

    await _assert_free()


async def test_the_claim_ends_when_the_stream_fails(claims):
    async def broken():
        raise RuntimeError("graph down")
        yield  # pragma: no cover -- makes this a generator

    with pytest.raises(RuntimeError):
        await anext(await _click(broken))

    await _assert_free()


async def test_the_claim_ends_when_the_request_is_cancelled(claims):
    running = asyncio.Event()

    async def waiting():
        running.set()
        await asyncio.Event().wait()
        yield  # pragma: no cover -- makes this a generator

    request = asyncio.ensure_future(anext(await _click(waiting)))
    await running.wait()
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request

    await _assert_free()


async def test_the_claim_ends_when_the_stream_cannot_be_opened(claims):
    async def _open():
        raise RuntimeError("no manager")

    with pytest.raises(RuntimeError):
        await stall_pending.guarded_resume("s1", ANSWER, MagicMock(), _open)

    await _assert_free()
