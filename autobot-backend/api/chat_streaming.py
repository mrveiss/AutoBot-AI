# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""SSE streaming helpers for the chat endpoints (Issue #398), moved out of ``api/chat.py`` (#18430).

Both generators hand the AUTHENTICATED caller's role and scope (org, user) to the workflow manager. The scope is whose
AI lines are decided, so it must come from the session, never from the request's own ``context`` bag.
"""

import json
from types import MappingProxyType, SimpleNamespace
from typing import AsyncIterator

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from api.chat_response_metadata import reply_metadata_of
from autobot_shared.category_defaults import CategoryDefaults
from autobot_shared.error_utils import safe_http_detail
from autobot_shared.llm_provider_names import raised_refusal
from autobot_shared.logging_manager import get_logger
from autobot_shared.principal import resolve_principal_id
from autobot_shared.time_utils import utc_timestamp
from chat_command_gate import commands_refused
from chat_workflow.delta_stream import STREAM_FORMAT_DELTA, STREAM_FORMATS, delta_stream_scope
from chat_workflow.reasoning_kwargs import chat_turn_request_kwargs
from chat_workflow.slash_turn import HTTP_REQUEST_SCOPE_KEY
from llm_shared.models import INCOMPLETE_FINISH_REASON
from services.chat_budget_gate import ChatBudgetExceeded
from slash_secrets_command import masked_chat_text

logger = get_logger(__name__)


def principal_scope(current_user: dict | None) -> dict:
    """The AUTHENTICATED principal's org and user, for the AI lines' scope (#18430)."""
    user = current_user or {}
    # #19241: the canonical claim order (#13688), shared with provider sign-in and the LLM principal.
    return {"org_id": user.get("org_id"), "user_id": resolve_principal_id(user)}


async def attachments_allowed(chat_id: str, current_user: dict | None, request) -> bool:
    """Whether the STRICT session posture passes: a global admin, or the recorded owner by username (#20195).

    The one validator (``security.session_posture.validate_strict``), not a copy: no shared-session grant, no org
    admin, no ``log_only`` pass. Any refusal or failure to learn the owner is False; a session the posture would
    merely claim (``legacy_unowned``) has no files of the caller's to attach.
    """
    from security.session_company import enforce_session_company
    from security.session_posture import validate_strict

    try:
        await enforce_session_company(chat_id, request, current_user)  # #21997: another company's chat reads nothing
        decision = await validate_strict(chat_id, current_user or {}, request)
    except HTTPException as exc:
        logger.info("Attachments not read for chat %s...: strict posture refused (%s)", chat_id[:8], exc.status_code)
        return False
    return decision.get("reason") != "legacy_unowned"


def _text_field(request_data: dict, key: str) -> str:
    """The string at *key* (empty when absent); anything else is the client's error, not a scanner crash (400)."""
    value = request_data.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=f"{key} must be a string")
    return value


def resume_decision(request_data: dict, chat_id: str) -> dict:
    """What ``POST /chats/{id}/resume`` hands the paused graph: the verdict, plus a stall question's answer (#21022).

    Free text is scanned before it reaches the model (#16561); ``answer`` is present only when the person gave one.
    """
    from security.chat_message_safety import scan_chat_message

    reason, answer = _text_field(request_data, "reason"), _text_field(request_data, "answer")
    if refused := commands_refused(reason, answer):  # #24482: both reach the model
        raise HTTPException(status_code=400, detail=refused)
    decision = {
        "approved": request_data.get("approved", False),
        "reason": scan_chat_message(reason, chat_id),  # #16561
    }
    if answer:
        from autobot_shared.ssot_config import config

        decision["answer"] = scan_chat_message(answer[: config.llm.chat_stall_answer_max_chars], chat_id)
    return decision


async def resume_attachment_verdict(manager, chat_id: str, current_user: dict | None, request) -> bool:
    """This resume request's STRICT verdict; a caller failing it cannot resume an attachment turn or chat (#20195).

    The refusal is a 404, as for a foreign conversation, and nothing resumes. An unreadable checkpoint or durable
    mark is refused too. An ordinary turn keeps the default ownership posture the route already applied.

    A chat with no recorded owner is a defect nobody claims (#20025): a global admin passes STRICT and can resume;
    any other user sees the same 404 as for a foreign chat, so that turn waits for an admin rather than being
    approvable by a user who cannot be shown to own it.
    """
    from chat_workflow.attachment_context import checkpoint_carries_floor
    from chat_workflow.attachment_floor import chat_used_attachment

    if await attachments_allowed(chat_id, current_user, request):
        return True
    try:
        carries = await checkpoint_carries_floor(manager, chat_id)
    except Exception as exc:  # noqa: BLE001 -- cannot tell an ordinary turn from an attachment one: refuse
        logger.warning("Resume refused for chat %s...: checkpoint unreadable (%s)", chat_id[:8], type(exc).__name__)
        carries = True
    # A checkpoint from before the chat was marked carries no stamp: the durable mark decides too (unreadable: True).
    carries = carries or await chat_used_attachment(chat_id)
    if carries:
        raise HTTPException(status_code=404, detail="Chat session not found")
    return False


async def attach_scope(current_user: dict | None, chat_id: str, request, context: dict | None) -> dict:
    """``principal_scope`` plus ``attachment_access``: True only for a turn that names attachments and passes STRICT."""
    scope = principal_scope(current_user)
    scope[HTTP_REQUEST_SCOPE_KEY] = request  # #24470: a /secrets command acts as this request's person
    scope["attachment_access"] = bool((context or {}).get("attachments")) and await attachments_allowed(
        chat_id, current_user, request
    )
    return scope


#: The one SSE header set for every chat stream (#23259): ``X-Accel-Buffering`` keeps a reverse proxy from buffering.
SSE_HEADERS = MappingProxyType({"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"})


def parse_stream_format(request_data: dict) -> str | None:
    """The request's ``stream_format`` (#23257): ``"delta"`` opts in; None or ``"cumulative"`` is today's stream."""
    value = request_data.get("stream_format")
    if value is not None and not (isinstance(value, str) and value in STREAM_FORMATS):
        raise HTTPException(status_code=422, detail=f"stream_format must be one of {sorted(STREAM_FORMATS)}")
    return value


async def _workflow_frames(manager, chat_id: str, message: str, context: dict, auth: tuple, delta: bool):
    """The workflow's messages as dicts; in delta mode (#23257) each ended reply is followed by its final frame.

    A workflow error still sends the open replies' final frames before it propagates (so the error event follows
    them). A cancelled request (``CancelledError`` / ``GeneratorExit``) cannot yield, so it sends none.
    """
    role, scope = auth
    stream = manager.process_message_stream(
        session_id=chat_id, message=message, context=context, auth_role=role, auth_scope=scope
    )
    if not delta:
        async for msg in stream:
            yield msg.to_dict() if hasattr(msg, "to_dict") else msg
        return
    with delta_stream_scope() as frames:
        try:
            async for msg in stream:
                for out in frames.process(msg.to_dict() if hasattr(msg, "to_dict") else msg):
                    yield out
        except Exception:
            for out in frames.finish():
                yield out
            raise
        for out in frames.finish():
            yield out


async def _stream_chat_workflow_messages(
    chat_workflow_manager,
    chat_id: str,
    message: str,
    context: dict,
    request_id: str,
    auth_role: str | None = None,
    auth_scope: dict | None = None,
    stream_format: str | None = None,
):
    """Stream chat workflow messages as SSE events (Issue #398: extracted).

    ``stream_format="delta"`` (#23257) sends each reply's new text only, then one final frame with the whole text.
    """
    try:
        logger.debug("[%s] Starting stream for chat_id=%s", request_id, chat_id)
        evt = {"type": "start", "session_id": chat_id, "request_id": request_id}
        yield f"data: {json.dumps(evt)}\n\n"

        logger.debug("[%s] Processing message: %s...", request_id, masked_chat_text(message)[:50])
        message_count = 0
        delta = stream_format == STREAM_FORMAT_DELTA
        frames = _workflow_frames(chat_workflow_manager, chat_id, message, context, (auth_role, auth_scope), delta)
        async for msg_data in frames:
            message_count += 1
            yield f"data: {json.dumps(msg_data)}\n\n"

        logger.info("[%s] Stream complete: %d messages", request_id, message_count)
        yield f"data: {json.dumps({'type': 'end', 'request_id': request_id})}\n\n"

    except Exception as e:
        logger.error("[%s] Streaming error: %s", request_id, e, exc_info=True)
        content = raised_refusal(e) or safe_http_detail(e, "stream_error")
        evt = {"type": "error", "content": content, "request_id": request_id}
        yield f"data: {json.dumps(evt)}\n\n"


async def _stream_direct_response(
    chat_workflow_manager,
    chat_id: str,
    message: str,
    remember_choice: bool,
    request_id: str,
    auth_role: str | None = None,
    auth_scope: dict | None = None,
):
    """Stream direct response for approvals/denials (Issue #398: extracted)."""
    try:
        start_evt = {"type": "start", "session_id": chat_id, "request_id": request_id}
        yield f"data: {json.dumps(start_evt)}\n\n"

        async for msg in chat_workflow_manager.process_message_stream(
            session_id=chat_id,
            message=message,
            context={"remember_choice": remember_choice},
            auth_role=auth_role,
            auth_scope=auth_scope,
        ):
            msg_data = msg.to_dict() if hasattr(msg, "to_dict") else msg
            yield f"data: {json.dumps(msg_data)}\n\n"

        yield f"data: {json.dumps({'type': 'end', 'request_id': request_id})}\n\n"

    except Exception as e:
        logger.error("[%s] Direct response streaming error: %s", request_id, e, exc_info=True)
        error_data = {
            "type": "error",
            "content": "Error processing command approval",
            "request_id": request_id,
        }
        yield f"data: {json.dumps(error_data)}\n\n"


async def _stream_graph_resume(
    chat_workflow_manager,
    chat_id: str,
    decision: dict,
    request_id: str,
    attachment_access: bool = False,
    auth_scope: dict | None = None,
):
    """Stream graph resume after command approval interrupt (#1043), as the caller (#16845 gate, #19241).

    ``attachment_access`` is THIS request's STRICT session-posture verdict (#20195): it replaces the one the
    interrupted turn checkpointed, so only an owner or admin who passes now gets file text in the resumed answer.
    """
    try:
        evt = {"type": "start", "session_id": chat_id, "request_id": request_id}
        yield f"data: {json.dumps(evt)}\n\n"

        async for msg in chat_workflow_manager.resume_graph(
            session_id=chat_id, decision=decision, attachment_access=attachment_access, auth_scope=auth_scope
        ):
            msg_data = msg.to_dict() if hasattr(msg, "to_dict") else msg
            yield f"data: {json.dumps(msg_data)}\n\n"

        yield (f"data: {json.dumps({'type': 'end', 'request_id': request_id})}\n\n")

    except Exception as e:
        logger.error("[%s] Graph resume error: %s", request_id, e, exc_info=True)
        evt = {
            "type": "error",
            "content": "An internal error occurred",
            "request_id": request_id,
        }
        yield f"data: {json.dumps(evt)}\n\n"


# ====================================================================
# Direct LLM stream: POST /chat/stream (#23416)
# ====================================================================


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event)}\n\n"


async def _stream_turn_text(llm_service, message, turn, request_id: str, usage: dict) -> AsyncIterator[str]:
    """The turn's text chunks from the one ``LLMService.stream``; ``usage`` is filled from the final chunk."""
    extras = chat_turn_request_kwargs(turn.reasoning_effort, *turn.thinking)  # #20922 thinking, #23428 CHAT tier
    async for text in llm_service.stream(
        turn.llm_context,
        conversation_id=message.session_id,
        model_name=message.model,
        provider_name=message.provider,
        request_id=request_id,
        usage_sink=usage,
        **extras,
    ):
        yield text


async def _relay_chunks(llm_service, message, turn, request_id: str, usage: dict, parts: list, failures: list):
    """A ``chunk`` event per text chunk, kept in ``parts``.

    A failure after some text is put in ``failures``, so the caller can keep that text (#24603); one before any
    text raises.
    """
    try:
        async for text in _stream_turn_text(llm_service, message, turn, request_id, usage):
            parts.append(text)
            chunk = {"type": "chunk", "content": text, "session_id": message.session_id, "timestamp": utc_timestamp()}
            yield _sse(chunk)
    except Exception as exc:
        if not "".join(parts).strip():
            raise
        logger.error("[%s] Streaming error after part of the answer: %s", request_id, exc)
        failures.append(exc)


def _incomplete_event(end: dict) -> dict:
    """The ``error`` event that closes a turn whose partial text was stored, in place of its ``end`` event."""
    content = "The answer is incomplete: it stopped with an error. The text received so far is kept."
    return {**end, "type": "error", "content": content, "timestamp": utc_timestamp()}


async def _end_streamed_turn(
    chat_api, message, turn, manager, request_id: str, text: str, usage: dict, finish_reason: str = "stop"
) -> dict:
    """Store the streamed reply as ``/chat`` stores its reply and return the ``end`` event.

    Model and usage are the stream's own report (``usage`` as the provider filled it), stamped by the same
    ``reply_metadata_of`` the blocking route uses; a reply with no text is an error and stores nothing.
    """
    if not text.strip():
        raise RuntimeError("the model returned no answer text")
    reported = SimpleNamespace(model=usage.pop("model", None), usage=usage, finish_reason=finish_reason)
    reply = {"content": text, "role": CategoryDefaults.ROLE_ASSISTANT, "metadata": reply_metadata_of(reported)}
    message_id = await chat_api._store_and_log_ai_response(reply, message.session_id, request_id, manager)
    overflow = await chat_api._apply_context_overflow(
        manager, message.session_id, turn.model_name, reported, turn.chat_context
    )
    metadata = dict(reply["metadata"])
    if overflow.get("warning_triggered"):
        metadata["context_warning"] = chat_api._context_warning(overflow)
    return {"type": "end", "message_id": message_id, "metadata": metadata}


async def _generate_llm_stream(message, chat_history_manager, llm_service, request_id: str, turn):
    """SSE events of one streamed turn: ``start``, a ``chunk`` per text chunk as it arrives, then ``end``.

    ``turn`` is prepared by ``stream_chat_response`` before the response opens (``_prepare_turn``, as
    ``process_chat_message`` does) and stored with the same reply storage, so the stored reply carries the same
    message type, model and real usage on both routes. The safety scan runs upstream in ``stream_message()``.
    """
    from api import chat as chat_api  # the turn helpers live there, and tests patch them there

    try:
        yield _sse({"type": "start", "session_id": message.session_id})
        parts: list[str] = []
        usage: dict = {}
        failures: list = []
        async for event in _relay_chunks(llm_service, message, turn, request_id, usage, parts, failures):
            yield event
        done_reason = usage.pop("done_reason", "stop")  # the provider's own word, and no token count
        finish_reason = INCOMPLETE_FINISH_REASON if failures else done_reason
        end = await _end_streamed_turn(
            chat_api, message, turn, chat_history_manager, request_id, "".join(parts), usage, finish_reason
        )
        yield _sse(_incomplete_event(end) if failures else end)
    except ChatBudgetExceeded as exc:  # the user reads why, as on /chat (#16845)
        yield _sse({"type": "error", "content": exc.message, "timestamp": utc_timestamp()})
    except Exception as e:
        logger.error("Streaming error: %s", e)
        content = raised_refusal(e) or "Error generating response"
        yield _sse({"type": "error", "content": content, "timestamp": utc_timestamp()})


async def stream_chat_response(
    message, chat_history_manager, llm_service, request_id: str, author_id: str | None = None
) -> StreamingResponse:
    """Stream chat response for real-time communication (Issue #398: refactored).

    The turn is prepared before the response opens, so a bad session id or an unknown provider is the real
    4xx ``HTTPException`` and not a 200 stream that ends in a generic error event; ``author_id`` is the caller's
    principal, stored on the user message as ``/chat`` stores it (#3282).
    """
    from api import chat as chat_api

    if refused := commands_refused(message.content):  # #24482: before anything is stored or sent to a model
        events = [{"type": "start"}, {"type": "chunk", "content": refused}, {"type": "end"}]
        frames = (_sse({**event, "session_id": message.session_id}) for event in events)
        return StreamingResponse(frames, media_type="text/event-stream", headers=dict(SSE_HEADERS))
    turn = await chat_api._prepare_turn(message, chat_history_manager, author_id)
    return StreamingResponse(
        _generate_llm_stream(message, chat_history_manager, llm_service, request_id, turn),
        media_type="text/event-stream",
        headers={
            **SSE_HEADERS,  # #23259: the one set, X-Accel-Buffering included
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "Cache-Control",
        },
    )
