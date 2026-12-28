# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The stall question a paused chat graph is waiting on, read from its checkpoint (#21022).

One reader (``pending_stall_question``) serves both consumers: ``POST /chats/{id}/resume`` binds a request to the
question it answers, and ``GET /chat/sessions/{id}`` restores the card (stall question or approval, #21237) for a
person who reloaded while it was open.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import uuid
from dataclasses import dataclass
from typing import Any, AsyncIterator, Dict, List

from fastapi import HTTPException

from autobot_shared.coordination.work_claims import (
    CLAIM_TTL_S,
    ClaimConflict,
    ClaimUnavailable,
    release_scope,
    renew,
    try_acquire,
)
from autobot_shared.logging_manager import get_logger
from autobot_shared.time_utils import utc_timestamp

from . import turn_control

logger = get_logger(__name__)

QUESTION_TYPE = "human_question"
APPROVAL_TYPE = "command_approval_request"  # the graph's request_approval interrupt (#21237)
NOTHING_TO_RESUME_CODE = "nothing_to_resume"  # the client keys on this; the other 409s of the route differ
NOTHING_TO_RESUME = {"code": NOTHING_TO_RESUME_CODE, "message": "Nothing to resume"}
NOT_WAITING_CODE = "not_the_waiting_request"  # the client keys on this too
NOT_WAITING = {"code": NOT_WAITING_CODE, "message": "This request is not the one waiting for an answer"}


@dataclass(frozen=True)
class Pause:
    """What a chat graph's checkpoint is waiting on: interrupt values, and the nodes still to run (#21939)."""

    interrupts: List[Any]
    next_nodes: tuple
    stored_decision: Dict[str, Any] | None = None  # the approval decision already taken, if any

    @property
    def nothing_to_resume(self) -> bool:
        """No interrupt and no node left to run: a resume would start the graph at its entry node, state empty."""
        return not self.interrupts and not self.next_nodes

    @property
    def unfinished(self) -> bool:
        """Nodes left to run and no question or card waiting: a run that stopped partway, continued as it stands."""
        return not self.interrupts and bool(self.next_nodes)


async def read_pause(manager: Any, session_id: str) -> Pause:
    """The pause state of the graph for *session_id*. Raises when the checkpoint is unreadable."""
    from .graph import get_compiled_graph

    graph = await get_compiled_graph(manager)
    return pause_of(await graph.aget_state({"configurable": {"thread_id": session_id}}))


def pause_of(snapshot: Any) -> Pause:
    """The pause state of one checkpoint snapshot."""
    interrupts = [
        getattr(pending, "value", None)
        for task in getattr(snapshot, "tasks", None) or ()
        for pending in getattr(task, "interrupts", None) or ()
    ]
    stored = (getattr(snapshot, "values", None) or {}).get("approval_decision")
    return Pause(interrupts, tuple(getattr(snapshot, "next", None) or ()), stored)


def _stall_question(interrupts: List[Any]) -> Dict[str, Any] | None:
    return next((v for v in interrupts if isinstance(v, dict) and v.get("type") == QUESTION_TYPE), None)


async def pending_stall_question(manager: Any, session_id: str) -> Dict[str, Any] | None:
    """The question the graph for *session_id* is interrupted on, or None. Raises when the checkpoint is unreadable."""
    return _stall_question((await read_pause(manager, session_id)).interrupts)


def _is_stall_resume(request_data: dict) -> bool:
    return "answer" in request_data or "question_id" in request_data


RESUME_CLAIM_AGENT = "chat-resume"
_RENEW_EVERY_S = CLAIM_TTL_S / 3  # two renewals may fail before the claim lapses


def _claim_scope(chat_id: str) -> str:
    """The claim scope of *chat_id*: hashed, as an imported chat's id may hold characters a scope cannot."""
    return "queue:chat-resume-" + hashlib.sha256(chat_id.encode("utf-8")).hexdigest()


async def acquire_answer_lock(chat_id: str) -> str:
    """Hold the per-chat answer claim (the one work-claim registry); returns its task id.

    Check + resume cannot interleave: a second concurrent answer finds it held and gets 409. The claim is short-lived
    (the registry's default) and renewed while the answer's stream runs, so a lost worker does not block the chat long.
    """
    task_id = uuid.uuid4().hex
    try:
        outcome = await try_acquire(
            _claim_scope(chat_id), agent_id=RESUME_CLAIM_AGENT, task_id=task_id, intent="answer a paused chat"
        )
    except ClaimUnavailable:
        raise HTTPException(status_code=503, detail="The answer could not be recorded; try again")
    if isinstance(outcome, ClaimConflict):
        raise HTTPException(status_code=409, detail="This request is already being answered")
    return task_id


async def release_answer_lock(chat_id: str, task_id: str) -> None:
    """Give the claim back. Shielded: a client that went away cancels the request, not the release.

    A failed release is logged only: the answer has been given by then, and the claim lapses by itself.
    """
    release = release_scope(_claim_scope(chat_id), agent_id=RESUME_CLAIM_AGENT, task_id=task_id)
    try:
        await asyncio.shield(release)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Answer claim not released for chat %s...: %s", chat_id[:8], type(exc).__name__)


async def _keep_renewing(chat_id: str, task_id: str) -> None:
    """Renew the answer claim until it is gone, for no longer than a turn may run.

    A failed renewal is tried again at the next interval. The end keeps a stream nobody closed from blocking the chat.
    """
    for _ in range(math.ceil(turn_control.CHAT_TURN_TIMEOUT_SECONDS / _RENEW_EVERY_S)):
        await asyncio.sleep(_RENEW_EVERY_S)
        try:
            held = await renew(_claim_scope(chat_id), agent_id=RESUME_CLAIM_AGENT, task_id=task_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Answer claim not renewed for chat %s...: %s", chat_id[:8], type(exc).__name__)
            continue
        if not held:
            logger.warning("Answer claim lost for chat %s... while its answer still runs", chat_id[:8])
            return


async def release_after(stream: Any, chat_id: str, task_id: str) -> AsyncIterator[Any]:
    """Yield *stream*, renewing the answer claim meanwhile, then free it however it ends.

    A stream never started is not renewed: its claim lapses by itself.
    """
    renewing = asyncio.create_task(_keep_renewing(chat_id, task_id))
    try:
        async for item in stream:
            yield item
    finally:
        renewing.cancel()
        await release_answer_lock(chat_id, task_id)
        await asyncio.gather(renewing, return_exceptions=True)


async def check_resume_binding(manager: Any, chat_id: str, request_data: dict) -> None:
    """Refuse a resume that does not name what the paused graph waits on now: the question, or the approval card.

    An explicit empty ``answer`` is a valid "stop here". All turns of a chat share one checkpoint, so the card on a
    person's screen may no longer be the waiting one. A checkpoint that cannot be read cannot be compared: 503.
    """
    stall = _is_stall_resume(request_data)
    try:
        pause = await read_pause(manager, chat_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Resume binding unread for chat %s...: %s", chat_id[:8], type(exc).__name__)
        raise HTTPException(status_code=503, detail="The pending request could not be read; try again")
    if stall:
        _check_answer(pause, request_data)
    else:
        _check_approval(pause, request_data)


def _check_answer(pause: Pause, request_data: dict) -> None:
    pending = _stall_question(pause.interrupts)
    if pending is None:
        raise HTTPException(status_code=409, detail="No question is waiting for an answer")
    if "answer" not in request_data or request_data.get("question_id") != pending.get("question_id"):
        raise HTTPException(status_code=409, detail="The request does not answer the pending question")


def _check_approval(pause: Pause, request_data: dict) -> None:
    if pause.nothing_to_resume:  # #21939
        raise HTTPException(status_code=409, detail=NOTHING_TO_RESUME)
    if pause.unfinished and repeats_stored(pause.stored_decision, request_data):  # #21939
        return
    card = _approval_card(pause.interrupts)
    if card is None or not card.get("id") or request_data.get("card_id") != card["id"]:
        raise HTTPException(status_code=409, detail=NOT_WAITING)


def repeats_stored(stored: Dict[str, Any] | None, request_data: dict) -> bool:
    """Whether the request names the card already decided and says the same: it may continue, never change it."""
    if not stored or not stored.get("card_id") or request_data.get("card_id") != stored["card_id"]:
        return False
    return (request_data.get("approved") is True) == (stored.get("approved") is True)


def _question_message(question: Dict[str, Any], session_id: str) -> Dict[str, Any]:
    qid = question.get("question_id")
    return {
        "id": f"stall-{qid}",
        "sender": "assistant",
        "type": QUESTION_TYPE,
        "messageType": QUESTION_TYPE,
        "text": question.get("question", ""),
        "timestamp": utc_timestamp(),
        "metadata": {**question, "session_id": session_id},
    }


def _reopen(message: Dict[str, Any], qid: Any) -> bool:
    """Mark *message* unanswered when it is the card for *qid*: the graph is still paused on it."""
    meta = message.get("metadata") or {}
    if message.get("type") != QUESTION_TYPE or meta.get("question_id") != qid:
        return False
    message["metadata"] = {k: v for k, v in meta.items() if k not in ("answered", "answer_text")}
    return True


def _approval_card(interrupts: List[Any]) -> Dict[str, Any] | None:
    return next((v for v in interrupts if isinstance(v, dict) and v.get("type") == APPROVAL_TYPE), None)


def _approval_message(card: Dict[str, Any], session_id: str) -> Dict[str, Any]:
    """The history entry of an approval card the graph is paused on (#21237): the shape the live stream builds."""
    return {
        "id": f"approval-{card.get('id')}",
        "sender": "assistant",
        "type": APPROVAL_TYPE,
        "messageType": APPROVAL_TYPE,
        "text": card.get("content") or "Command approval required",
        "timestamp": utc_timestamp(),
        "metadata": {
            **(card.get("metadata") or {}),
            "card_id": card.get("id"),  # also for a card checkpointed without it
            "requires_approval": True,
            "session_id": session_id,
        },
    }


def _with_approval_card(messages: List[Dict[str, Any]], card: Dict[str, Any], session_id: str) -> List[Dict[str, Any]]:
    """*messages* holding the waiting approval card, under its ``card_id``.

    A card stored before cards carried that id is updated in place: no second one is added for it to be answered by.
    """
    message = _approval_message(card, session_id)
    stored = next((m for m in messages if m.get("id") == message["id"]), None)
    if stored is None:
        return [*messages, message]
    stored["metadata"] = {**(stored.get("metadata") or {}), "card_id": card.get("id")}
    return messages


async def with_pending_question(request: Any, session_id: str, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """*messages* plus the card the paused graph waits on, when history lacks it (#21022, #21237).

    One checkpoint read serves both interrupts: the stall question (a stale ``answered`` card is reopened) and the
    approval card of ``request_approval``, which the graph path never persists.
    """
    manager = getattr(request.app.state, "chat_workflow_manager", None)
    if manager is None:
        return messages
    try:
        interrupts = (await read_pause(manager, session_id)).interrupts
    except Exception as exc:  # noqa: BLE001 -- history still loads without the card
        logger.debug("No pending card restored for chat %s...: %s", session_id[:8], type(exc).__name__)
        return messages
    if (question := _stall_question(interrupts)) is not None:
        found = [_reopen(m, question.get("question_id")) for m in messages]
        return messages if any(found) else [*messages, _question_message(question, session_id)]
    if (card := _approval_card(interrupts)) is not None:
        return _with_approval_card(messages, card, session_id)
    return messages


async def guarded_resume(chat_id: str, request_data: dict, manager: Any, open_stream: Any) -> Any:
    """Check the resume binding and open its stream under the per-chat claim, so one answer runs at a time.

    The claim is held until the returned stream ends (``release_after``) or the check / open fails. The caller
    settles access (#20195) BEFORE this, so a refused caller gets its 404, never a pause-state 409 (#21939).
    """
    task_id = await acquire_answer_lock(chat_id)
    try:
        await check_resume_binding(manager, chat_id, request_data)
        stream = await open_stream()
    except BaseException:
        await release_answer_lock(chat_id, task_id)
        raise
    return release_after(stream, chat_id, task_id)
