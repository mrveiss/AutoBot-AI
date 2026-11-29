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

from .state_messages import workflow_message_from_state
from .turn_control import REASON_CLIENT_CANCEL, REASON_DISCONNECT, REASON_ERROR, REASON_TIMEOUT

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


def _approval_line(step: Dict[str, Any]) -> str:
    """One plain line for an approved step of the turn: what was approved and how it ended."""
    what = redact_text(str(step.get("command") or step.get("tool") or step.get("name") or "a tool call"))
    code = step.get("return_code")
    ended = f"exit code {code}" if code is not None else str(step.get("status") or "result not recorded")
    return f"Approved and run: {what} ({ended})"


def _approval_records(history: List[Dict[str, Any]]) -> List[WorkflowMessage]:
    """The approval of each approved step, as a transcript entry; the call's own output is already stored."""
    return [
        WorkflowMessage(type="response", content=_approval_line(step), metadata={UNFINISHED_METADATA_KEY: True})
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


async def _checkpointed(graph: Any, session_id: str) -> Dict[str, Any] | None:
    """The last checkpointed state; None when the graph already finished (its own node persisted the turn)."""
    try:
        snapshot = await graph.aget_state({"configurable": {"thread_id": session_id}})
    except Exception as exc:  # noqa: BLE001 - the closing entry is still worth storing without the steps
        logger.warning("Could not read the unfinished turn's checkpoint for session %s: %s", session_id, exc)
        return {}
    if snapshot is not None and not getattr(snapshot, "next", True):
        return None  # persist_conversation ran: the turn's record is already stored
    return dict(getattr(snapshot, "values", None) or {})


async def record_unfinished_turn(manager: Any, graph: Any, session_id: str, reason: str) -> None:
    """Store the steps a turn ran plus a closing "did not finish" entry (#22018).

    Called from the turn's own teardown, so the cancelled / disconnected / timed-out / failed endings all share it.
    """
    state = await _checkpointed(graph, session_id)
    if state is None:
        return
    messages = [workflow_message_from_state(m) for m in state.get("workflow_messages", []) if m.get("content")]
    records = _approval_records(state.get("execution_history", []))
    closing = _closing_entry(reason, state.get("turn_id", ""))
    await manager._persist_workflow_messages(session_id, [*records, *messages, closing], [])
