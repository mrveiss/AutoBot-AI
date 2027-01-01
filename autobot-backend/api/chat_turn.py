# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Client-callable cancel for a session's current chat turn (#17273, stop control).

POST /api/chat/sessions/{session_id}/turn/cancel

Owner-only (``validate_strict_hidden``: STRICT posture, a foreign id answers 404 like an unknown one,
#20413). Idempotent: with no turn running it answers ``status="no_active_turn"`` instead of failing, so a
stop button pressed just as the reply finishes is not an error. The cancel runs the same teardown a
client disconnect does (``chat_workflow.turn_control``), so it reaches the
in-flight LLM call.

What is cancelled (``?scope=``, #16805). The access check is the same for both, so in a shared chat a
participant who does not pass it cancels nothing.

* ``chat`` (default, the Stop button): every running turn of the chat, whoever sent it, approval waits included.
* ``own`` (interrupting by voice): only turns the caller sent before this request, and none that waits for an
  approval. With sign-in switched off everybody is the same user.

A write that has begun is not cut off. The request does not wait for it: ``finishing`` is true while a stopped turn
has not ended. In a shared chat it can also be true because somebody else's turn still runs.
"""

from typing import Dict, Literal

from fastapi import APIRouter, Depends, Query, Request

from api.schemas_chat_turn import TurnCancelData
from api.schemas_common import DataResponse
from auth_middleware import get_current_user
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from chat_workflow.thread_slot import thread_held
from chat_workflow.turn_cancel_bus import CancelOutcome, request_cancel
from chat_workflow.turn_control import REASON_CLIENT_CANCEL, cancel_turn, is_finishing
from chat_workflow.turn_marks import now_order, turn_user
from security.session_posture import validate_strict_hidden

router = APIRouter(tags=["chat"])
logger = get_logger(__name__)


def _status(outcome: CancelOutcome) -> str:
    if outcome.cancelled:
        return "cancelled"
    return "no_active_turn" if outcome.confirmed else "unconfirmed"


@router.post(
    "/chat/sessions/{session_id}/turn/cancel",
    response_model=DataResponse[TurnCancelData],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="cancel_chat_turn",
    error_code_prefix="CHAT_TURN",
)
async def cancel_chat_turn(
    session_id: str,
    request: Request,
    current_user: Dict = Depends(get_current_user),
    scope: Literal["chat", "own"] = Query("chat", description="chat: every turn; own: the caller's turns only"),
):
    """Cancel the turn currently running for *session_id* (owner only, on whichever worker)."""
    # STRICT: this tears a run down and drops its checkpoint, so it never rides the default
    # posture's log_only mode, which lets a non-owner who knows the id through.
    await validate_strict_hidden(session_id, request, must_exist=True)
    narrowed = {"before": now_order(), "user": turn_user(current_user)} if scope == "own" else None
    outcome = await request_cancel(session_id, REASON_CLIENT_CANCEL, cancel_turn, scope=narrowed)
    logger.info("Turn cancel requested: session=%s cancelled=%d", session_id, outcome.cancelled)
    finishing = outcome.cancelled > 0 and (is_finishing(session_id) or await thread_held(session_id))
    return DataResponse(
        data=TurnCancelData(
            session_id=session_id,
            status=_status(outcome),
            cancelled_turns=outcome.cancelled,
            finishing=finishing,
        )
    )
