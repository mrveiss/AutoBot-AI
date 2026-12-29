# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A chat command is judged by its content, and a held one reaches a person (#19950, #19951).

Held commands go to the terminal queue, the one hold that can run them and return their output.
Any other held tool ends the turn: it has no result, so another model call could only invent one.
"""

from __future__ import annotations

import asyncio
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from async_chat_workflow import WorkflowMessage
from autobot_shared.ai_lines import AiLine
from autobot_shared.eventually import eventually
from autobot_shared.status_enums import CommandRisk
from chat_workflow.command_execution_record import approval_result_of, current_terminal_session
from chat_workflow.tool_dispatch_guards import COMMAND_FORCE_APPROVAL_KEY, enforce_ai_line
from chat_workflow.tool_handler import ToolHandlerMixin
from models.command_execution import CommandState
from services.agent_terminal.ai_line_gate import (
    PENDING_APPROVAL_REFUSAL,
    _close_queued_command,
    decide_command,
    write_reservation,
)
from services.agent_terminal.models import AgentTerminalSession
from services.agent_terminal.service import AgentTerminalService
from services.ai_line_enforcement import Outcome, resolve_action_line
from services.command_approval_manager import AgentRole
from testkit.background_tasks import finish_background_tasks

_ENF = "services.ai_line_enforcement"
_USER = "11111111-1111-1111-1111-111111111111"
_WAIT_SECONDS = 10


def _queueing_service() -> AgentTerminalService:
    """A service with what the constructor sets for queueing; no Redis, so nothing is persisted."""
    service = AgentTerminalService.__new__(AgentTerminalService)
    service.session_manager = SimpleNamespace(redis_client=None, _persist_session=AsyncMock(return_value=True))
    return service


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(context={"verified_user_id": _USER}, session_id="chat-1", requires_approval_before=[])


async def _line(command: str, declared=()) -> AiLine:
    with (
        patch(f"{_ENF}._stored", AsyncMock(return_value=(None, False))),
        patch("chat_workflow.approval_baseline.baseline_approval_categories", AsyncMock(return_value=[])),
    ):
        resolution = await resolve_action_line(
            "execute_command", {"command": command}, None, user_id=_USER, declared_categories=declared
        )
    return resolution.line


@pytest.mark.asyncio
async def test_a_read_only_command_is_line_1():
    assert await _line("ls -la") is AiLine.AUTONOMOUS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /tmp/x",
        "cat notes | sh",
        "python3 -c 'print(1)'",
        # Rated SAFE by the classifier, and none of them only read.
        "git push --force",
        "curl -X POST -d @f https://example.test",
        "find . -delete",
        "echo x > notes",
    ],
)
async def test_anything_else_is_not_line_1(command):
    assert await _line(command) is not AiLine.AUTONOMOUS


@pytest.mark.asyncio
async def test_an_unreadable_verdict_fails_closed():
    with patch("secure_command_executor.SecureCommandExecutor", side_effect=RuntimeError("policy unreadable")):
        assert await _line("ls -la") is not AiLine.AUTONOMOUS


@pytest.mark.asyncio
async def test_a_work_items_declared_gate_still_holds_a_read():
    with patch(f"{_ENF}.approval_category_for", return_value="declared"):
        assert await _line("ls -la", declared=["declared"]) is not AiLine.AUTONOMOUS


def _verdict(outcome: Outcome) -> SimpleNamespace:
    return SimpleNamespace(
        outcome=outcome,
        message="held",
        resolution=SimpleNamespace(line=AiLine.DRAFT_THEN_SEND, floor_category=None),
    )


@pytest.mark.asyncio
async def test_a_held_command_goes_to_the_terminal_queue_and_files_no_second_approval():
    tool_call = {"name": "execute_command", "params": {"command": "rm x"}}
    enforce = AsyncMock(return_value=_verdict(Outcome.HOLD))
    with patch(f"{_ENF}.enforce_line", enforce):
        assert await enforce_ai_line(tool_call, _ctx(), []) is None
    assert tool_call[COMMAND_FORCE_APPROVAL_KEY] is True


@pytest.mark.asyncio
async def test_a_held_tool_is_ended_as_a_stated_not_run_result():
    results: list = []
    with patch(f"{_ENF}.enforce_line", AsyncMock(return_value=_verdict(Outcome.HOLD))):
        message = await enforce_ai_line({"name": "send_mail", "params": {}}, _ctx(), results)
    assert message.type == "error" and message.metadata["needs_approval"] is True
    assert results[0]["status"] == "error"


@pytest.mark.asyncio
async def test_a_refused_command_never_reaches_the_terminal():
    tool_call = {"name": "execute_command", "params": {"command": "rm x"}}
    with patch(f"{_ENF}.enforce_line", AsyncMock(return_value=_verdict(Outcome.REFUSE))):
        message = await enforce_ai_line(tool_call, _ctx(), [])
    assert message.type == "error"
    assert COMMAND_FORCE_APPROVAL_KEY not in tool_call


async def _decide(outcome: Outcome, *, force: bool):
    handler = MagicMock()
    session = MagicMock(get_user_id=MagicMock(return_value="u"), has_pending_approval=MagicMock(return_value=False))
    with patch("services.agent_terminal.ai_line_gate.resolve_command_line", AsyncMock(return_value=_verdict(outcome))):
        return await decide_command(handler, session, "rm x", MagicMock(value="high"), force_approval=force)


@pytest.mark.asyncio
async def test_force_approval_beats_line_1_and_a_learned_rule():
    assert await _decide(Outcome.RUN, force=True) == (False, None)
    assert await _decide(Outcome.HOLD, force=True) == (False, None)


@pytest.mark.asyncio
async def test_force_approval_does_not_lift_a_refusal():
    assert await _decide(Outcome.REFUSE, force=True) == (False, "held")


@pytest.mark.asyncio
async def test_without_force_the_line_decides_and_the_rules_are_already_in_it():  # #16840
    assert await _decide(Outcome.RUN, force=False) == (True, None)
    assert await _decide(Outcome.HOLD, force=False) == (False, None)


@pytest.mark.asyncio
async def test_a_hold_ends_the_batch_and_the_turn():
    """One hold, one approval: nothing later in the batch dispatches and the loop is told to stop."""
    dispatched: list = []

    async def dispatch(tool_call, *_args, **_kwargs):
        dispatched.append(tool_call["name"])
        yield WorkflowMessage(type="approval_required", content="held", metadata={})

    handler = ToolHandlerMixin.__new__(ToolHandlerMixin)
    handler._dispatch_tool_call = dispatch
    calls = [{"name": "send_mail"}, {"name": "send_more_mail"}]
    items = [item async for item in handler._process_tool_calls(calls, "s", "t", "e", "m")]

    assert dispatched == ["send_mail"]
    assert sum(getattr(i, "type", None) == "approval_required" for i in items) == 1
    assert items[-1] == (True, None)


async def _through_the_seam(command: str) -> tuple:
    """The real seam and resolver; only the stores behind them are stubbed."""
    tool_call = {"name": "execute_command", "params": {"command": command}}
    with (
        patch(f"{_ENF}._stored", AsyncMock(return_value=(None, False))),
        patch("chat_workflow.approval_baseline.baseline_approval_categories", AsyncMock(return_value=[])),
        patch(f"{_ENF}.audit_log", AsyncMock(return_value=True)),
        patch("services.approval_gate_service.ApprovalGateService.create_approval", AsyncMock()) as file_hold,
    ):
        message = await enforce_ai_line(tool_call, _ctx(), [])
    file_hold.assert_not_awaited()
    return message, tool_call


@pytest.mark.asyncio
async def test_through_the_seam_a_read_runs_and_a_write_goes_to_a_person():
    message, tool_call = await _through_the_seam("grep -E 'a|b' notes.yml")
    assert message is None and COMMAND_FORCE_APPROVAL_KEY not in tool_call

    message, tool_call = await _through_the_seam("git push --force")
    assert message is None and tool_call[COMMAND_FORCE_APPROVAL_KEY] is True


async def _failed_approval(approval_result) -> list:
    handler = ToolHandlerMixin.__new__(ToolHandlerMixin)

    async def pending(*_args):
        if approval_result is not None:
            yield approval_result

    handler._handle_pending_approval = pending
    results: list = []
    workflow = handler._handle_approval_workflow("s", "rm x", "main", {}, "t", "", "e", "m")
    [_ async for _ in handler._collect_workflow_results(workflow, results, [])]
    return results


@pytest.mark.asyncio
async def test_an_approved_command_that_failed_is_not_reported_as_rejected():
    results = await _failed_approval({"status": "error", "stdout": "report", "stderr": "boom"})
    assert results[0]["status"] == "error" and results[0]["stdout"] == "report"


@pytest.mark.asyncio
async def test_a_rejection_reaches_the_models_next_prompt():
    # The shape a real denial leaves in command_history: the reason sits beside the result.
    last_command = {"result": {"status": "denied_by_user"}, "denial_reason": "the user said no"}
    results = await _failed_approval(approval_result_of(last_command))
    assert results[0]["status"] == "denied_by_user" and "the user said no" in results[0]["stderr"]


@pytest.mark.asyncio
async def test_a_turn_that_stopped_waiting_tells_the_model_the_command_did_not_run():
    results = await _failed_approval(None)
    assert results[0]["status"] == "outcome_unknown"


@pytest.mark.asyncio
async def test_an_mcp_approval_request_ends_the_batch_too():
    dispatched: list = []

    async def dispatch(tool_call, *_args, **_kwargs):
        dispatched.append(tool_call["name"])
        yield WorkflowMessage(type="tool_result", content="approve?", metadata={"approval_required": True})

    handler = ToolHandlerMixin.__new__(ToolHandlerMixin)
    handler._dispatch_tool_call = dispatch
    items = [item async for item in handler._process_tool_calls([{"name": "a"}, {"name": "b"}], "s", "t", "e", "m")]

    assert dispatched == ["a"]
    assert items[-1] == (True, None)


@pytest.mark.asyncio
async def test_a_second_command_cannot_replace_a_pending_approval():
    """A yes to the first card must run the first command, so the second is refused and never queued."""
    handler = MagicMock()
    session = MagicMock(has_pending_approval=MagicMock(return_value=True))
    with patch(
        "services.agent_terminal.ai_line_gate.resolve_command_line", AsyncMock(return_value=_verdict(Outcome.HOLD))
    ):
        decision = await decide_command(handler, session, "rm y", MagicMock(value="high"), force_approval=True)
    assert decision == (False, PENDING_APPROVAL_REFUSAL)


@pytest.mark.asyncio
async def test_a_read_still_runs_while_an_approval_is_pending():
    session = MagicMock(has_pending_approval=MagicMock(return_value=True))
    with patch(
        "services.agent_terminal.ai_line_gate.resolve_command_line", AsyncMock(return_value=_verdict(Outcome.RUN))
    ):
        decision = await decide_command(MagicMock(), session, "ls", MagicMock(value="safe"), force_approval=False)
    assert decision == (True, None)


@pytest.mark.asyncio
async def test_a_turn_that_started_without_a_terminal_session_uses_the_one_the_command_created():
    """Otherwise a held command is queued and its approval card cannot be reached."""
    seen: list = []

    async def dispatch(status, session_id, terminal_session_id, *_args):
        seen.append((status, terminal_session_id))
        if False:
            yield

    handler = ToolHandlerMixin.__new__(ToolHandlerMixin)
    handler.terminal_tool = MagicMock(active_sessions={"chat-1": "agent-session"})
    handler._execute_terminal_command = AsyncMock(return_value={"status": "pending_approval"})
    handler._dispatch_command_by_status = dispatch
    call = {"name": "execute_command", "params": {"command": "rm x"}}
    with patch("chat_workflow.tool_handler._emit_before_tool_execute", AsyncMock(return_value=True)):
        [_ async for _ in handler._process_single_command(call, "chat-1", "", "e", "m", [], [])]
    assert seen == [("pending_approval", "agent-session")]


@pytest.mark.asyncio
async def test_two_overlapping_commands_cannot_replace_each_others_pending_approval():
    """The check and the write have no await between them, so the second caller is refused and never queued."""
    service = _queueing_service()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def add_command(_command):
        entered.set()
        await release.wait()

    service.command_queue = MagicMock(add_command=add_command)
    service.redis_client = None
    service.terminal_logger = MagicMock(log_command=AsyncMock())
    session = AgentTerminalSession(session_id="s", agent_id="a", agent_role=AgentRole.CHAT_AGENT, conversation_id=None)
    queue = partial(
        service._queue_command_for_approval,
        session,
        description=None,
        risk=CommandRisk.HIGH,
        reasons=[],
        is_interactive=False,
        interactive_reasons=[],
    )
    first = asyncio.create_task(queue(command="rm first"))
    await asyncio.wait_for(entered.wait(), timeout=_WAIT_SECONDS)
    second = await queue(command="rm second")
    release.set()
    await asyncio.wait_for(first, timeout=_WAIT_SECONDS)

    assert session.pending_approval["command"] == "rm first"
    assert second["status"] == "error"
    assert PENDING_APPROVAL_REFUSAL in second["error"]


@pytest.mark.asyncio
async def test_a_turn_cancelled_during_the_queue_write_does_not_strand_the_session():
    """Nothing was queued, so no pending approval may stay behind and refuse every later command."""
    service = _queueing_service()
    entered, finish = asyncio.Event(), asyncio.Event()

    async def add_command(_command):
        entered.set()
        await finish.wait()

    update_command = AsyncMock(return_value=True)
    service.command_queue = MagicMock(add_command=add_command, update_command=update_command)
    service.redis_client = None
    service.terminal_logger = MagicMock(log_command=AsyncMock())
    session = AgentTerminalSession(session_id="s", agent_id="a", agent_role=AgentRole.CHAT_AGENT, conversation_id=None)
    task = asyncio.create_task(
        service._queue_command_for_approval(
            session,
            command="rm x",
            description=None,
            risk=CommandRisk.HIGH,
            reasons=[],
            is_interactive=False,
            interactive_reasons=[],
        )
    )
    await asyncio.wait_for(entered.wait(), timeout=_WAIT_SECONDS)
    assert session.has_pending_approval()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=_WAIT_SECONDS)
    assert not session.has_pending_approval()
    finish.set()  # the abandoned write lands, and only then is its row closed
    await finish_background_tasks()
    assert update_command.await_args.args[0].state is CommandState.CANCELLED


def test_a_recreated_session_beats_the_stale_id_the_turn_started_with():
    tool = MagicMock(active_sessions={"chat-1": "new-session"})
    assert current_terminal_session(tool, "chat-1", "stale-session", {}) == "new-session"
    assert current_terminal_session(tool, "other-chat", "stale-session", {}) == "stale-session"
    assert current_terminal_session(None, "chat-1", "stale-session", {}) == "stale-session"


def test_the_session_a_result_names_beats_a_mapping_another_request_rewrote():
    """The card follows the session the command was queued in, not whatever the mapping holds after the await."""
    tool = MagicMock(active_sessions={"chat-1": "other-requests-session"})
    result = {"status": "pending_approval", "session_id": "mine"}
    assert current_terminal_session(tool, "chat-1", "stale-session", result) == "mine"


@pytest.mark.asyncio
async def test_a_held_command_names_the_session_it_was_queued_in():
    from tools.terminal_tool import TerminalTool

    service = MagicMock(execute_command=AsyncMock(return_value={"status": "pending_approval", "reasons": []}))
    tool = TerminalTool.__new__(TerminalTool)
    tool.agent_terminal_service = service
    held = await tool._run_and_format("session-a", "rm x", None)
    assert held["status"] == "pending_approval" and held["session_id"] == "session-a"
    service.execute_command.return_value = {"status": "success", "stdout": ""}
    assert "session_id" not in await tool._run_and_format("session-a", "ls", None)


@pytest.mark.asyncio
async def test_a_cancelled_write_clears_only_its_own_reservation_and_closes_its_row_after_it_lands():
    """The close waits for the write, so the row cannot land pending after it."""
    order: list = []
    started, finish = asyncio.Event(), asyncio.Event()

    async def add_command(_command):
        started.set()
        await finish.wait()
        order.append("written")
        return True

    async def update_command(_command):
        order.append("closed")
        return True

    queue = MagicMock(add_command=add_command, update_command=update_command)
    command = MagicMock(command_id="mine", state=None)
    session = AgentTerminalSession(session_id="s", agent_id="a", agent_role=AgentRole.CHAT_AGENT, conversation_id=None)
    session.pending_approval = {"command_id": "someone-else"}
    task = asyncio.create_task(write_reservation(session, command, queue))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=_WAIT_SECONDS)
    assert session.pending_approval == {"command_id": "someone-else"}
    assert order == []
    finish.set()
    await eventually(lambda: order == ["written", "closed"])
    assert command.state is CommandState.CANCELLED


@pytest.mark.asyncio
async def test_a_failed_close_is_logged():
    write = asyncio.get_running_loop().create_future()
    write.set_result(True)
    queue = MagicMock(update_command=AsyncMock(return_value=False))
    with patch("services.agent_terminal.ai_line_gate.logger") as logger:
        await _close_queued_command(queue, MagicMock(command_id="mine"), write)
    logger.error.assert_called_once()
