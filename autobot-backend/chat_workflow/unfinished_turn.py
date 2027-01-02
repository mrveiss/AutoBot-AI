# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a turn leaves in the transcript when it ends without finishing (#22018).

``persist_conversation`` is the graph's last node, so a turn that is cancelled, disconnected, timed out or failed
before it never wrote the steps it had already run: an approved command executed on the host and the stored chat
held nothing but the user's message. ``record_unfinished_turn`` reads the last checkpoint of the turn and stores
what is in it through the one persistence path every completed turn uses (``_persist_workflow_messages``), then a
closing entry saying in plain words that the turn did not finish.
"""

from __future__ import annotations

from typing import Any, Dict, List

from async_chat_workflow import WorkflowMessage
from autobot_shared.logging_manager import get_logger
from autobot_shared.secret_redaction import redact_text
from type_defs.common import MessageTypes

from .models import filter_internal_prompts
from .state_messages import workflow_message_from_state
from .step_outcome import did_execute
from .turn_control import REASON_CLIENT_CANCEL, REASON_DISCONNECT, REASON_ERROR, REASON_TIMEOUT
from .typed_values import mask_replies

logger = get_logger(__name__)

UNFINISHED_METADATA_KEY = "turn_unfinished"

_STEPS_NOTE = " Steps that already ran are kept above."
_STOPPED = "This turn did not finish: it was stopped before the assistant gave an answer." + _STEPS_NOTE
UNFINISHED_TEXT: Dict[str, str] = {
    REASON_CLIENT_CANCEL: _STOPPED,
    REASON_DISCONNECT: "This turn did not finish: the connection closed before the assistant gave an answer."
    + _STEPS_NOTE,
    REASON_TIMEOUT: "This turn did not finish: it ran out of time before the assistant gave an answer." + _STEPS_NOTE,
    REASON_ERROR: "This turn did not finish: an error stopped it before the assistant gave an answer." + _STEPS_NOTE,
}
NOT_STARTED_TEXT = "This message was stopped before the assistant started on it. Your message is saved."
STILL_RUNNING = "Still running when this turn stopped waiting for it: {what}. Its result is added when it ends."


def _note(content: str, kind: str = MessageTypes.SYSTEM.value) -> WorkflowMessage:
    return WorkflowMessage(type=kind, content=content, metadata={UNFINISHED_METADATA_KEY: True})


async def record_note(manager: Any, session_id: str, content: str, kind: str = MessageTypes.SYSTEM.value) -> None:
    """Add one entry about a turn to the chat."""
    await manager._persist_workflow_messages(session_id, [_note(content, kind)], [], selected_model="")


def write_notes(writes: list, strays: list) -> List[WorkflowMessage]:
    """What was carried out after the last checkpoint, and what is still running (#16805)."""
    return [_note(line) for line in writes] + [_note(STILL_RUNNING.format(what=what)) for _task, what in strays]


def _approval_line(step: Dict[str, Any]) -> str:
    """One plain line for an approved step of the turn: what was approved and whether, and how, it ran."""
    what = redact_text(str(step.get("command") or step.get("tool") or step.get("name") or "a tool call"))
    if not did_execute(step):
        return f"Approved, did not run: {what}"
    code = step.get("return_code")
    ended = f"exit code {code}" if code is not None else str(step.get("status") or "completed")
    return f"Approved and run: {what} ({ended})"


def _approval_records(history: List[Dict[str, Any]]) -> List[WorkflowMessage]:
    """The approval of each approved step, as a transcript entry; the call's own output is already stored."""
    return [
        WorkflowMessage(
            type=MessageTypes.SYSTEM.value, content=_approval_line(step), metadata={UNFINISHED_METADATA_KEY: True}
        )
        for step in history
        if isinstance(step, dict) and step.get("approved") is True
    ]


def _closing_entry(reason: str, turn_id: str) -> WorkflowMessage:
    text = UNFINISHED_TEXT.get(reason, UNFINISHED_TEXT[REASON_ERROR])
    return WorkflowMessage(
        type="error",
        content=text,
        metadata={UNFINISHED_METADATA_KEY: True, "reason": reason, "turn_id": turn_id},
    )


async def _snapshot_values(graph: Any, session_id: str) -> tuple[Any, Dict[str, Any]]:
    snapshot = await graph.aget_state({"configurable": {"thread_id": session_id}})
    return snapshot, dict(getattr(snapshot, "values", None) or {})


async def previous_turn_id(graph: Any, session_id: str, prior: Dict[str, str]) -> None:
    """Record the turn id the thread's checkpoint carries before a new turn starts (see ``_checkpointed``)."""
    try:
        prior["turn_id"] = str((await _snapshot_values(graph, session_id))[1].get("turn_id") or "")
    except Exception as exc:  # noqa: BLE001 - without it the new turn's steps are not trusted, never guessed
        logger.warning("Could not read the previous turn's checkpoint for session %s: %s", session_id, exc)


async def owns_checkpoint(graph: Any, session_id: str, own: str, prior: Dict[str, str] | None) -> bool:
    """True when the thread's checkpoint is this turn's to drop, or holds no turn at all (#16805).

    *own* is the turn's id once it has one. Without it, a new turn owns only an id the thread did not carry
    before it began (*prior*), and a resume that never read its id owns none.
    """
    try:
        found = str((await _snapshot_values(graph, session_id))[1].get("turn_id") or "")
    except Exception as exc:  # noqa: BLE001 - unknown is not ours
        logger.warning("Could not read whose checkpoint session %s carries: %s", session_id, exc)
        return False
    if not found:
        return True
    if own:
        return found == own
    return prior is not None and "turn_id" in prior and found != prior["turn_id"]


async def _checkpointed(
    graph: Any, session_id: str, prior: Dict[str, str] | None, own: str = ""
) -> Dict[str, Any] | None:
    """The last checkpointed state of *this* turn; None when the graph already finished it.

    *prior* is None for a resume (the checkpoint is the turn's own). For a new turn it holds the turn id the thread
    carried before the turn began: a checkpoint still carrying that id (or one we never learned the id of) is the
    previous turn's, which ``initialize`` has not yet reset, so only the closing entry is stored.
    """
    try:
        snapshot, values = await _snapshot_values(graph, session_id)
    except Exception as exc:  # noqa: BLE001 - the closing entry is still worth storing without the steps
        logger.warning("Could not read the unfinished turn's checkpoint for session %s: %s", session_id, exc)
        return {}
    if prior is not None and ("turn_id" not in prior or values.get("turn_id", "") == prior["turn_id"]):
        return {}
    if own and values.get("turn_id", "") not in ("", own):
        return {}  # another turn's: its steps are not this one's to store
    if values and snapshot is not None and not getattr(snapshot, "next", True):
        return None  # persist_conversation ran: the turn's record is already stored
    return values


def _turn_messages(state: Dict[str, Any]) -> List[WorkflowMessage]:
    """The turn's checkpointed messages; an empty internal marker stays: it carries the model and usage of a step."""
    return [
        workflow_message_from_state(m)
        for m in state.get("workflow_messages", [])
        if m.get("content") or (m.get("metadata") or {}).get("internal")
    ]


def _iteration_responses(state: Dict[str, Any]) -> List[str]:
    """The turn's prose per iteration, padded with "" up to the last iteration that stored a message.

    ``persist_conversation`` groups each iteration's entries and stamps its token usage and model on them. An
    unfinished turn has no prose for the iteration that was cut off, but its steps still belong to one (#22123).
    """
    responses = mask_replies([filter_internal_prompts(r) for r in state.get("all_llm_responses", [])])  # #23893, #24000
    tagged = (int((m.get("metadata") or {}).get("iteration") or 0) for m in state.get("workflow_messages", []))
    last = max(tagged, default=0)
    return responses + [""] * (last - len(responses))


async def record_ending(manager: Any, session_id: str, reason: str, notes: List[WorkflowMessage]) -> None:
    """The record of a turn that has no checkpoint: what was carried out, and that it did not finish."""
    entries = [*notes, _closing_entry(reason, "")]
    await manager._persist_workflow_messages(session_id, entries, [], selected_model="")


async def record_unfinished_turn(
    manager: Any,
    graph: Any,
    session_id: str,
    reason: str,
    prior: Dict[str, str] | None = None,
    own: str = "",
    notes: List[WorkflowMessage] | None = None,
) -> None:
    """Store the steps a turn ran plus a closing "did not finish" entry (#22018).

    Called from the turn's own teardown, so the cancelled / disconnected / timed-out / failed endings all share it.
    The closing entry carries ``metadata.turn_unfinished`` and ``reason`` so a client can key off them to localise.
    """
    state = await _checkpointed(graph, session_id, prior, own)
    if notes:  # carried out since the last checkpoint; stored whatever the checkpoint says
        await manager._persist_workflow_messages(session_id, notes, [], selected_model="")
    if state is None:
        return
    model = (state.get("llm_params") or {}).get("selected_model", "")
    records = _approval_records(state.get("execution_history", []))
    if records:  # the approvals lead, as the person gave them before the commands ran
        await manager._persist_workflow_messages(session_id, records, [], selected_model=model)
    closing = _closing_entry(reason, state.get("turn_id", ""))
    await manager._persist_workflow_messages(
        session_id,
        [*_turn_messages(state), closing],
        _iteration_responses(state),
        selected_model=model,
        turn_id=state.get("turn_id", ""),
    )
