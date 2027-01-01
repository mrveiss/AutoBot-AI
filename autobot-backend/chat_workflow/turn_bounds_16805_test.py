# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a turn may claim, how long it keeps others waiting, and the claim it holds meanwhile (#16805)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from langgraph.types import Command

from api import chat as chat_api
from api import chat_turn
from autobot_shared.coordination import work_claims
from autobot_shared.coordination.work_claims import ClaimUnavailable
from autobot_shared.eventually import eventually
from chat_workflow import graph as graph_module
from chat_workflow import thread_slot
from chat_workflow import tool_handler as tool_handler_module
from chat_workflow import turn_cancel_bus, turn_control, turn_marks, unfinished_turn
from chat_workflow.approval_messages import runs_command
from testkit import turn_stand_ins
from testkit.turn_stand_ins import Manager, StandInGraph, end, hang, send

chat, turn_redis = turn_stand_ins.chat, turn_stand_ins.turn_redis  # fixtures
pytestmark = pytest.mark.usefixtures("turn_redis")

_PAUSED = {"turn_id": "paused", "workflow_messages": [{"type": "command_output", "content": "old step"}]}


async def _held_elsewhere() -> thread_slot.Slot:
    """The thread, claimed as another worker's turn claims it."""
    other = thread_slot.Slot("s")
    await other.take(lambda: False)
    return other


def _watch_takes(monkeypatch) -> list:
    """For each take of the thread from now on: what its check of this process has answered so far."""
    takes: list = []
    real_take = thread_slot.Slot.take

    async def take(slot, local_busy, on_lost=None):
        answers: list = []
        takes.append(answers)

        def noted() -> bool:
            answers.append(local_busy())
            return answers[-1]

        await real_take(slot, noted, on_lost)

    monkeypatch.setattr(thread_slot.Slot, "take", take)
    return takes


@pytest.mark.parametrize("message", ["again", Command(resume={"approved": True})], ids=["message", "resume"])
@pytest.mark.asyncio
async def test_a_turn_stopped_before_it_started_claims_no_steps(chat, message):
    other = await _held_elsewhere()
    graph = StandInGraph()
    graph.values = dict(_PAUSED)
    request = send(Manager(chat), graph, message)
    await eventually(lambda: turn_control.has_active_turn("s"))

    await turn_control.cancel_turn("s")
    await asyncio.wait_for(request.task, 5)

    assert graph.runs == 0 and "old step" not in chat
    graph_module.delete_thread_checkpoints.assert_not_awaited()
    kinds = [m.type for m in request.out]
    if isinstance(message, str):
        assert chat == ["again", unfinished_turn.NOT_STARTED_TEXT] and kinds == ["cancelled"]
    else:  # an error event makes the page offer the decision again
        assert chat == [turn_control.NOT_APPLIED_TEXT] and kinds == ["error", "cancelled"]
        assert request.out[0].metadata == {"i18n_key": "chat.turn.notApplied"}
    await other.release()


@pytest.mark.asyncio
async def test_a_resume_that_finds_the_thread_busy_leaves_the_approval_open(chat, monkeypatch):
    monkeypatch.setattr(thread_slot, "SLOT_WAIT_SECONDS", 0.1)
    other = await _held_elsewhere()
    graph = StandInGraph()
    graph.values = dict(_PAUSED)
    request = send(Manager(chat), graph, Command(resume={"approved": True}))
    await asyncio.wait_for(request.task, 5)

    assert graph.runs == 0 and chat == [turn_control.BUSY_RESUME_TEXT]
    assert [(m.type, m.content) for m in request.out] == [("error", turn_control.BUSY_RESUME_TEXT)]
    assert request.out[0].metadata == {"i18n_key": "chat.turn.busyResume"}
    graph_module.delete_thread_checkpoints.assert_not_awaited()
    await other.release()


@pytest.mark.asyncio
async def test_a_new_message_does_not_replace_a_resume_that_has_not_started(chat, monkeypatch):
    other = await _held_elsewhere()
    order: list = []
    takes = _watch_takes(monkeypatch)

    async def note(_graph, graph_input):
        order.append("message" if isinstance(graph_input, dict) else "resume")

    resume_graph, next_graph = StandInGraph(note), StandInGraph(note)
    resume = send(Manager(chat), resume_graph, Command(resume={"approved": True}))
    await eventually(lambda: turn_control.has_active_turn("s"))
    message = send(Manager(chat), next_graph, "and?")
    # a turn asks for the thread only after it has told the earlier ones to stop
    await eventually(lambda: len(takes) == 2 and takes[1])

    assert not resume.task.done() and resume.out == []
    await other.release()
    await asyncio.wait_for(asyncio.gather(resume.task, message.task), 5)
    assert order == ["resume", "message"]


@pytest.mark.asyncio
async def test_the_next_turn_waits_for_the_record_of_a_cancelled_turn_that_never_started(chat, monkeypatch):
    record_gate = asyncio.Event()

    class _SlowRecord(Manager):
        async def _persist_workflow_messages(self, *args, **kwargs):
            await record_gate.wait()
            await super()._persist_workflow_messages(*args, **kwargs)

    other = await _held_elsewhere()
    first = send(_SlowRecord(chat), StandInGraph(), "one")
    await eventually(lambda: turn_control.has_active_turn("s"))
    await turn_control.cancel_turn("s", wait=False)
    await eventually(lambda: "one" in chat)
    await other.release()
    takes = _watch_takes(monkeypatch)
    next_graph = StandInGraph()
    second = send(Manager(chat), next_graph, "two")
    # two rounds of asking without starting, or the start that must not happen
    await eventually(lambda: next_graph.runs or (takes and len(takes[0]) >= 2))

    assert next_graph.runs == 0 and takes[0][:2] == [True, True]
    record_gate.set()
    await asyncio.wait_for(asyncio.gather(first.task, second.task, return_exceptions=True), 5)
    assert next_graph.runs == 1
    assert chat == ["one", unfinished_turn.NOT_STARTED_TEXT]


@pytest.mark.asyncio
async def test_a_silent_stream_sends_keepalives(chat, monkeypatch):
    monkeypatch.setattr(turn_control, "KEEPALIVE_SECONDS", 0.05)
    request = send(Manager(chat), StandInGraph(hang), "hi")

    await eventually(lambda: len(request.out) >= 2)

    assert {(m.type, m.content, m.metadata["keepalive"]) for m in request.out} == {("progress", "", True)}
    await end(request)


@pytest.mark.asyncio
async def test_stop_answers_while_a_write_is_still_finishing(chat, monkeypatch):
    monkeypatch.setattr(chat_turn, "validate_strict_hidden", AsyncMock())
    monkeypatch.setattr(turn_cancel_bus, "CHAT_TURN_CANCEL_ACK_TIMEOUT_SECONDS", 0.2)
    gate = asyncio.Event()

    async def write():
        await gate.wait()
        return {"return_code": 0}

    async def run(*_):
        await turn_marks.finish_write(write(), "command sleep")

    graph = StandInGraph(run)
    request = send(Manager(chat), graph, "go")
    await asyncio.wait_for(graph.started.wait(), 5)
    response = await asyncio.wait_for(
        chat_turn.cancel_chat_turn("s", MagicMock(), current_user={"username": "bob"}, scope="chat"), 5
    )

    assert response.data.cancelled_turns == 1 and response.data.finishing is True
    assert not request.task.done()
    gate.set()
    await asyncio.wait_for(request.task, 5)
    assert "Carried out: command sleep (exit code 0)" in chat


@pytest.mark.asyncio
async def test_the_fallback_path_records_a_write_that_ends_after_the_limit(chat, monkeypatch):
    monkeypatch.setattr(turn_marks, "WRITE_WAIT_SECONDS", 0.05)
    started, gate = asyncio.Event(), asyncio.Event()

    async def write():
        await gate.wait()
        return {"return_code": 0}

    class _Legacy(Manager):
        async def _process_message_stream_legacy(self, *_):
            started.set()
            await turn_marks.finish_write(write(), "command sleep")
            yield

    async def consume():
        async for _ in turn_control.stream_legacy_turn(_Legacy(chat), "s", "old path", {}):
            pass

    task = asyncio.create_task(consume())
    await asyncio.wait_for(started.wait(), 5)
    await turn_control.cancel_turn("s", wait=False)
    await asyncio.wait_for(task, 5)
    gate.set()

    await eventually(
        lambda: "Finished after the turn stopped waiting. Carried out: command sleep (exit code 0)" in chat
    )


@pytest.mark.parametrize(
    "result, line",
    [
        ({"status": "success"}, "Carried out: x (success)"),
        ({"status": "created"}, "Carried out: x (created)"),
        ({"success": True, "status": "open"}, "Carried out: x (open)"),
        ({"return_code": 2, "status": "error"}, "Carried out: x (exit code 2)"),
        ({"status": "error"}, "Attempted, did not report success: x"),
        ({"success": False}, "Attempted, did not report success: x"),
        ({"status": "denied_by_user"}, None),
        ({"status": "pending_approval"}, None),
        ({"success": False, "bridge": None}, None),
        ({"result": {"status": "blocked"}}, None),
    ],
)
@pytest.mark.asyncio
async def test_only_what_ran_is_called_carried_out(result, line):
    done = asyncio.get_running_loop().create_future()
    done.set_result(result)
    assert turn_marks.write_turn_report(done, "x") == line


@pytest.mark.asyncio
async def test_a_later_message_is_seen_and_an_older_one_arriving_late_does_not_hide_it(chat, monkeypatch):
    bob = {"username": "bob"}
    await turn_marks.claim_turn("s", bob)
    older = turn_marks.claimed()
    await turn_marks.claim_turn("s", bob)
    newer = turn_marks.claimed()

    assert await turn_marks.newer_message_accepted("s", older) is True
    assert await turn_marks.newer_message_accepted("s", newer) is False
    monkeypatch.setattr(turn_marks, "now_order", lambda: older.order)  # accepted earlier, written last
    await turn_marks.claim_turn("s", bob)
    assert await turn_marks.newer_message_accepted("s", older) is True

    graph = StandInGraph()
    late = send(Manager(chat), graph, "too late")
    await asyncio.wait_for(late.task, 5)
    assert graph.runs == 0 and chat[0] == "too late"


@pytest.mark.asyncio
async def test_the_claim_is_renewed_and_a_turn_that_loses_it_is_told(turn_redis, monkeypatch):
    monkeypatch.setattr(thread_slot, "SLOT_TTL_SECONDS", 0.06)
    renewals, lost = [], asyncio.Event()

    async def renew(scope, *, task_id, **_):
        renewals.append(scope)
        return turn_redis.claims.get(scope) == task_id

    async def on_lost():
        lost.set()

    monkeypatch.setattr(thread_slot, "renew", renew)
    slot = thread_slot.Slot("s")
    await slot.take(lambda: False, on_lost)
    await eventually(lambda: len(renewals) >= 3)
    assert not lost.is_set()

    turn_redis.claims[renewals[0]] = "another"
    await asyncio.wait_for(lost.wait(), 5)
    await slot.release()
    assert turn_redis.claims[renewals[0]] == "another"


@pytest.mark.asyncio
async def test_a_turn_whose_thread_another_turn_holds_ends_and_keeps_its_hands_off_the_checkpoint(
    chat, turn_redis, monkeypatch
):
    monkeypatch.setattr(thread_slot, "SLOT_TTL_SECONDS", 0.06)
    graph = StandInGraph(hang)
    request = send(Manager(chat), graph, "hi")
    await eventually(lambda: graph.runs)  # the claim is held and renewed by now

    turn_redis.claims.update(dict.fromkeys(turn_redis.claims, "another"))
    await asyncio.wait_for(request.task, 5)

    assert request.out[-1].type == "cancelled" and request.out[-1].metadata["reason"] == "error"
    graph_module.delete_thread_checkpoints.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_outage_ends_no_turn_and_the_claim_is_taken_when_it_is_over(turn_redis, monkeypatch):
    monkeypatch.setattr(thread_slot, "SLOT_TTL_SECONDS", 0.06)
    down, lost = [True], AsyncMock()

    async def try_acquire(scope, **kwargs):
        if down:
            raise ClaimUnavailable("down")
        return await turn_redis.claims.try_acquire(scope, **kwargs)

    async def renew(scope, *, task_id, **_):
        if down:
            raise ClaimUnavailable("down")
        return turn_redis.claims.get(scope) == task_id

    monkeypatch.setattr(thread_slot, "try_acquire", try_acquire)
    monkeypatch.setattr(thread_slot, "renew", renew)
    slot = thread_slot.Slot("s")
    await slot.take(lambda: False, lost)
    await asyncio.sleep(0.1)
    down.clear()

    await eventually(lambda: list(turn_redis.claims.values()) == [slot.holder])
    lost.assert_not_awaited()
    await slot.release()
    assert not turn_redis.claims


@pytest.mark.asyncio
async def test_a_claim_that_landed_while_the_turn_was_cancelled_is_released(turn_redis, monkeypatch):
    landed = asyncio.Event()

    async def try_acquire(scope, **kwargs):
        await turn_redis.claims.try_acquire(scope, **kwargs)
        landed.set()
        await hang()

    monkeypatch.setattr(thread_slot, "try_acquire", try_acquire)
    slot = thread_slot.Slot("s")
    taking = asyncio.create_task(slot.take(lambda: False))
    await asyncio.wait_for(landed.wait(), 5)
    taking.cancel()
    await asyncio.gather(taking, return_exceptions=True)
    await slot.release()

    assert not turn_redis.claims


@pytest.mark.asyncio
async def test_a_failed_poll_does_not_start_a_turn_beside_the_holder(turn_redis, monkeypatch):
    monkeypatch.setattr(thread_slot, "_POLL_SECONDS", 0.01)
    down, polls = [], []

    async def try_acquire(scope, **kwargs):
        polls.append(bool(down))
        if down:
            raise ClaimUnavailable("down")
        return await turn_redis.claims.try_acquire(scope, **kwargs)

    monkeypatch.setattr(thread_slot, "try_acquire", try_acquire)
    holder, waiter = await _held_elsewhere(), thread_slot.Slot("s")
    taking = asyncio.create_task(waiter.take(lambda: False))
    await eventually(lambda: len(polls) >= 2)
    down.append(True)
    await eventually(lambda: polls.count(True) >= 3)
    assert not taking.done()

    monkeypatch.setattr(thread_slot, "SLOT_TTL_SECONDS", 0.1)  # errors now outlast the claim's life
    await asyncio.wait_for(taking, 5)
    down.clear()
    await waiter.release()
    await holder.release()


@pytest.mark.asyncio
async def test_a_command_held_for_approval_after_the_limit_is_withdrawn_and_said_so(chat, monkeypatch):
    monkeypatch.setattr(turn_marks, "WRITE_WAIT_SECONDS", 0.05)
    started, gate = asyncio.Event(), asyncio.Event()
    service = SimpleNamespace(approve_command=AsyncMock())
    handler = SimpleNamespace(terminal_tool=SimpleNamespace(agent_terminal_service=service))

    async def execute(_handler, _session_id, _command):
        started.set()
        await gate.wait()
        return {"status": "pending_approval", "session_id": "term-1"}

    async def run(*_):
        await runs_command(execute)(handler, "s", "rm x")

    request = send(Manager(chat), StandInGraph(run), "remove x")
    await asyncio.wait_for(started.wait(), 5)
    await turn_control.cancel_turn("s", wait=False)
    await asyncio.wait_for(request.task, 5)
    service.approve_command.assert_not_awaited()
    gate.set()

    line = "Finished after the turn stopped waiting. Not run, it needed an approval after the reply had stopped: "
    await eventually(lambda: line + "command rm x. The approval request was withdrawn." in chat)
    assert service.approve_command.await_args.kwargs["approved"] is False


@pytest.mark.asyncio
async def test_a_compose_approval_wait_that_fails_ends_the_wait(monkeypatch):
    turn = SimpleNamespace(awaiting_approval=False)
    turn_marks.CURRENT_TURN.set(turn)  # this test's own context
    turn_marks.mark_turn("awaiting_approval")
    monkeypatch.setattr(tool_handler_module, "poll_compose_approval", AsyncMock(side_effect=OSError("down")))

    with pytest.raises(OSError):
        await tool_handler_module.ToolHandlerMixin._poll_compose_approval(None, "approval")

    assert turn.awaiting_approval is False


@pytest.mark.asyncio
async def test_an_approval_request_that_fails_before_the_wait_ends_the_wait(monkeypatch):
    turn = SimpleNamespace(awaiting_approval=False)
    turn_marks.CURRENT_TURN.set(turn)  # this test's own context
    monkeypatch.setattr(tool_handler_module, "_emit_approval_required", AsyncMock(side_effect=OSError("down")))
    handler = tool_handler_module.ToolHandlerMixin()
    request = {"risk": "high", "command_id": "c1"}

    marked = []
    with pytest.raises(OSError):
        async for _ in handler._handle_approval_workflow("s", "rm x", "main", request, "t", "", "e", "m"):
            marked.append(turn.awaiting_approval)

    assert marked == [True]  # the card was shown while the turn waited
    assert turn.awaiting_approval is False


@pytest.mark.asyncio
async def test_the_claim_works_against_the_real_work_claim_registry(monkeypatch):
    """The stand-in accepts any argument; the registry does not."""
    pytest.importorskip("lupa")  # its scripts need a real EVAL
    import fakeredis.aioredis

    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(work_claims, "get_async_redis_client", AsyncMock(return_value=client))
    for name in ("try_acquire", "renew", "release_scope", "list_claims"):
        monkeypatch.setattr(thread_slot, name, getattr(work_claims, name))
    monkeypatch.setattr(thread_slot, "SLOT_WAIT_SECONDS", 0.1)
    holder, other = thread_slot.Slot("s"), thread_slot.Slot("s")

    await holder.take(lambda: False)
    assert await thread_slot.thread_held("s") is True
    assert await holder._keep() is True
    with pytest.raises(thread_slot.ThreadBusy):
        await other.take(lambda: False)
    await other.release()
    assert await thread_slot.thread_held("s") is True, "another holder's release changes nothing"
    await holder.release()
    assert await thread_slot.thread_held("s") is False


@pytest.mark.asyncio
async def test_the_resume_route_hands_its_claim_to_the_stream(monkeypatch):
    seen: list = []

    async def stream(*_, **__):
        seen.append(turn_marks.claimed())
        yield "data: x\n\n"

    async def opened(_chat_id, _data, _manager, opener):
        return await opener()

    monkeypatch.setattr(chat_api, "get_chat_workflow_manager", AsyncMock(return_value=MagicMock()))
    monkeypatch.setattr(chat_api, "resume_decision", lambda *_: {"approved": True})
    monkeypatch.setattr(chat_api, "resume_attachment_verdict", AsyncMock(return_value=False))
    monkeypatch.setattr(chat_api, "guarded_resume", opened)
    monkeypatch.setattr(chat_api, "_stream_graph_resume", stream)
    monkeypatch.setattr(chat_api, "principal_scope", lambda _user: None)

    response = await chat_api.resume_chat_graph(
        "s", current_user={"username": "bob"}, request_data={}, request=MagicMock(), ownership={}
    )
    async for _ in response.body_iterator:
        pass

    assert seen[0].user == turn_marks.turn_user({"username": "bob"}) and seen[0].order > 0
    assert seen[0].new_message is False


async def _send_message(monkeypatch, stream, scope: AsyncMock, **fields):
    """The message route's answer, with its services stood in."""
    history = SimpleNamespace(get_session=AsyncMock(return_value={}))
    monkeypatch.setattr(chat_api, "scan_chat_message", lambda message, _chat_id: message)
    monkeypatch.setattr(chat_api, "get_chat_history_manager", lambda _request: history)
    monkeypatch.setattr(chat_api, "get_chat_workflow_manager", AsyncMock(return_value=MagicMock()))
    monkeypatch.setattr(chat_api, "effective_thinking", lambda *_: (False, 0))
    monkeypatch.setattr(chat_api, "_validate_and_pin_provider", lambda *_: None)
    monkeypatch.setattr(chat_api, "attach_scope", scope)
    monkeypatch.setattr(chat_api, "_stream_chat_workflow_messages", stream)
    data = {"message": "hi", **fields}
    return await chat_api.send_chat_message_by_id(
        "s", request=MagicMock(), request_data=data, current_user={"username": "bob"}, ownership={}
    )


@pytest.mark.asyncio
async def test_the_message_route_hands_its_claim_to_the_stream(monkeypatch):
    seen: list = []

    async def stream(*_, **__):
        seen.append(turn_marks.claimed())
        yield "data: x\n\n"

    response = await _send_message(monkeypatch, stream, AsyncMock(return_value=None))
    async for _ in response.body_iterator:
        pass

    assert seen[0].user == turn_marks.turn_user({"username": "bob"}) and seen[0].new_message is True


@pytest.mark.parametrize(
    "scope, fields",
    [(AsyncMock(side_effect=HTTPException(404)), {}), (AsyncMock(return_value=None), {"stream_format": "unknown"})],
    ids=["attachments-refused", "unknown-format"],
)
@pytest.mark.asyncio
async def test_a_message_that_is_refused_stops_no_earlier_turn(monkeypatch, scope, fields):
    claim = AsyncMock()
    monkeypatch.setattr(chat_api, "claim_turn", claim)

    with pytest.raises(HTTPException):
        await _send_message(monkeypatch, MagicMock(), scope, **fields)

    claim.assert_not_awaited()
