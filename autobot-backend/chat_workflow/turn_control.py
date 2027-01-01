# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Lifecycle of one LangGraph chat turn: run, bound, cancel (#17273).

A turn used to be a bare ``asyncio.create_task`` drained through a queue, with
nothing between the consumer and the task. When the SSE client went away the
consumer unwound and the task kept going -- more LLM calls and tool executions
for a reply nobody would receive -- and nothing bounded how long it could run.

This module is the one place a turn starts and ends:

* the consumer always cancels and awaits the task on the way out, so a client
  disconnect stops the run and the cancellation reaches the in-flight LLM call;
* the run carries a total timeout (``AUTOBOT_CHAT_TURN_TIMEOUT_SECONDS``);
* a registry keyed by session lets a client-callable cancel stop the CURRENT
  turn through the same teardown path;
* a new message replaces the same user's earlier turns of that chat; a write
  that has begun is let finish (``turn_marks``), and no turn starts while an
  earlier one may still be writing (``thread_slot``), #16805;
* a turn that ends before its message was stored stores it, whatever ended it;
* each ending is logged with its reason, so a cancellation is distinguishable
  from a completion and from a failure.
"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import aclosing, asynccontextmanager
from functools import partial
from typing import Any, AsyncGenerator, Awaitable, Callable, Dict

import aiohttp

from async_chat_workflow import WorkflowMessage
from autobot_shared.bounded_queue import BoundedEventQueue
from autobot_shared.env_utils import env_float_clamped, env_int_clamped
from autobot_shared.http_egress_guard import EGRESS_POLICY
from autobot_shared.logging_manager import get_logger
from autobot_shared.monitoring.metrics.websocket import DROP_NS_QUEUES, DROP_REASON_TURN_PROGRESS_DROPPED
from constants.ttl_constants import TIMEOUT_HTTP_DEFAULT
from services.llm_default_route import ProviderTurnRefused, ollama_turn_model

from . import ollama_egress_origins, turn_cancel_bus  # noqa: F401  (registers the chat Ollama origins, #23502)
from .thread_slot import ThreadBusy
from .turn_marks import CURRENT_TURN, REDIS_CALL_SECONDS, claimed, newer_message_accepted
from .turn_registry import (  # noqa: F401 -- callers import several of these from here
    _REGISTRY,
    BUSY_RESUME_TEXT,
    BUSY_TEXT,
    NOT_APPLIED_TEXT,
    REASON_BUSY,
    REASON_CLIENT_CANCEL,
    REASON_DISCONNECT,
    REASON_ERROR,
    REASON_TIMEOUT,
    STILL_RUNNING_TEXT,
    _local_busy,
    _superseded_by,
    _Turn,
    has_active_turn,
    is_finishing,
    notice,
)
from .withheld_notice_delivery import delivering_withheld_notices

logger = get_logger(__name__)

#: Total wall-clock budget for one graph turn (#17273). Read as a module
#: attribute at the point of use so a test (or a reload) sees one value.
CHAT_TURN_TIMEOUT_SECONDS: float = env_float_clamped(
    "AUTOBOT_CHAT_TURN_TIMEOUT_SECONDS", default=1800.0, positive_finite=True
)

#: Total timeout for one streaming LLM request, connect included (#17273).
CHAT_LLM_CALL_TIMEOUT_SECONDS: float = env_float_clamped(
    "AUTOBOT_CHAT_LLM_CALL_TIMEOUT_SECONDS", default=600.0, positive_finite=True
)

CHAT_LLM_CALL_TIMEOUT_ENV = "AUTOBOT_CHAT_LLM_CALL_TIMEOUT_SECONDS"
#: The connect limit is the SSOT constant ``TIMEOUT_HTTP_DEFAULT`` (``autobot_shared.ssot_constants``; no env var).
LLM_CONNECT_TIMEOUT_NAME = "TIMEOUT_HTTP_DEFAULT"


class LlmCallTimeout(TimeoutError):
    """A limit on the capped LLM call fired (#23508): the total cap or the connect limit. Not the turn deadline."""

    def __init__(self, limit_name: str, seconds: float) -> None:
        super().__init__(f"LLM call exceeded {limit_name}={seconds}s")
        self.env_name = limit_name
        self.cap_seconds = seconds


#: What ends a whole turn: a model call passes these on instead of answering with its own error message.
TURN_ENDS = (LlmCallTimeout, ProviderTurnRefused)


def _fired_limit(exc: TimeoutError) -> LlmCallTimeout:
    """Name the limit behind *exc*: aiohttp's connect timeout is its own limit; any other is the total cap."""
    if isinstance(exc, aiohttp.ConnectionTimeoutError):
        return LlmCallTimeout(LLM_CONNECT_TIMEOUT_NAME, TIMEOUT_HTTP_DEFAULT)
    return LlmCallTimeout(CHAT_LLM_CALL_TIMEOUT_ENV, CHAT_LLM_CALL_TIMEOUT_SECONDS)


@asynccontextmanager
async def llm_call_cap():
    """Re-raise a ``TimeoutError`` from the capped LLM call as :class:`LlmCallTimeout` (#23508).

    Only ``TimeoutError`` converts. A ``CancelledError`` (client disconnect, turn cancel) passes through
    untouched. The turn's own deadline (``asyncio.timeout`` in ``_run_turn``) also reaches this scope as a
    ``CancelledError``; it becomes ``TimeoutError`` only at the outer scope, past this helper, so the deadline is
    never converted and ``_finish_failed`` still tells it apart by ``deadline_expired`` (#21938).
    """
    try:
        yield
    except TimeoutError as exc:
        raise _fired_limit(exc) from exc


@asynccontextmanager
async def capped_llm_post(http_client: Any, endpoint: str, payload: Any):
    """POST *payload* with the per-call cap and yield the response; a cap timeout is an :class:`LlmCallTimeout`.

    Owns the active-request slot ``post`` takes on success: released once when the scope exits, however it exits. A
    failed ``post`` already released its own slot before raising, so nothing is released on that path.
    """
    await ollama_turn_model(str(payload.get("model") or ""), named=True)  # a resumed turn too (#23730)
    timeout = aiohttp.ClientTimeout(total=CHAT_LLM_CALL_TIMEOUT_SECONDS, connect=TIMEOUT_HTTP_DEFAULT)
    async with (
        llm_call_cap(),
        await http_client.post(
            endpoint, json=payload, timeout=timeout, guard_egress=EGRESS_POLICY  # server-chosen LLM endpoint (SSOT)
        ) as response,
    ):
        try:
            yield response
        finally:
            await http_client.decrement_active()


#: #23256: messages buffered between a turn and its SSE consumer. Full-queue policy per message class:
#: progress (:data:`PROGRESS_TYPES`) drops the oldest progress message, counted; content is never dropped --
#: ``await emit_turn_message_async`` blocks the producer, and a synchronous ``emit_turn_message`` (the graph's
#: ``stream_callback`` cannot await) admits it past the bound with a warning (#23269 tracks making it block).
#: Terminal messages and the end sentinel are always admitted. Streaming chunks are content, whatever their type.
TURN_QUEUE_MAX = env_int_clamped("AUTOBOT_CHAT_TURN_QUEUE_MAX", 2000, 1, 1_000_000)
PROGRESS_TYPES = frozenset({"thought", "planning", "debug", "utility", "progress"})
#: A silent stream sends an event the page ignores this often, so a proxy with a 60s limit does not cut it.
KEEPALIVE_SECONDS = 15.0
KEEPALIVE_EVENT = {"type": "progress", "content": "", "metadata": {"keepalive": True}}
CANCELLED_MESSAGE = "Generation stopped."
TIMEOUT_MESSAGE = "The model is taking too long to respond. Please try again."
ERROR_MESSAGE = "An unexpected error occurred. Please try again."


async def _cancel(turn: _Turn, reason: str) -> None:
    """Cancel the turn's task once. A second cancel would cut its teardown short."""
    if turn.entered is not None:
        await turn.entered.wait()
    if turn.task.done() or turn.ending or turn.task.cancelling():
        return
    turn.reason = reason
    turn.task.cancel()


async def _not_ours() -> bool:
    return False


async def _end_unclaimed(turn: _Turn) -> None:
    """Another turn holds the thread: end this one, and leave the checkpoint to that one."""
    turn.owns = _not_ours
    await _cancel(turn, REASON_ERROR)


async def cancel_turn(
    session_id: str, reason: str = REASON_CLIENT_CANCEL, before: int | None = None, user: str = "", wait: bool = True
) -> int:
    """Cancel the running turns of *session_id* and, with *wait*, wait for their teardown.

    With *before*, only *user*'s turns from before then, and none that waits for an approval. Returns how many
    turns there were to cancel; 0 means there was nothing to cancel (idempotent).
    """
    turns = [t for t in _REGISTRY.turns.get(session_id, []) if t.task is not None and not t.task.done()]
    if before is not None:
        turns = [t for t in turns if _superseded_by(t, before, user)]
    for turn in turns:
        await _cancel(turn, reason)
    if turns and wait:  # wait(), not gather(): cancelling this caller must not cancel them
        # Limited, so a Stop request answers while a write finishes; the teardown goes on by itself.
        limit = turn_cancel_bus.CHAT_TURN_CANCEL_ACK_TIMEOUT_SECONDS / 2
        await asyncio.wait([t.task for t in turns], timeout=limit)
    return len(turns)


async def _supersede_earlier(turn: _Turn) -> None:
    """Before a new message's turn runs: tell the earlier ones to stop, or stop if a later one is in (#16805).

    That they HAVE stopped is not learned here: the thread claim says so (``thread_slot``).
    """
    claim = claimed()
    if claim is None or not (claim.new_message and claim.user):
        return
    await turn.listening.wait()  # from here a later message's cancel reaches this turn
    if await newer_message_accepted(turn.session_id, claim):
        turn.reason = REASON_CLIENT_CANCEL
        raise asyncio.CancelledError
    scope = {"before": claim.order, "user": claim.user}
    try:
        async with asyncio.timeout(2 * REDIS_CALL_SECONDS):
            await turn_cancel_bus.request_cancel(turn.session_id, REASON_CLIENT_CANCEL, _no_local_turn, scope=scope)
    except TimeoutError:
        logger.warning("Could not tell other workers to stop the earlier turns of session %s", turn.session_id)
    await cancel_turn(turn.session_id, REASON_CLIENT_CANCEL, wait=False, **scope)


async def _no_local_turn(_session_id: str, _reason: str, **_scope: Any) -> int:
    return 0


async def _drop_checkpoint(session_id: str) -> None:
    """Issue #1475: a half-run checkpoint would poison the session's next turn."""
    from .graph import delete_thread_checkpoints

    try:
        await delete_thread_checkpoints(session_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not drop checkpoint for session %s: %s", session_id, exc)


async def _withdraw_unshown(turn: _Turn) -> "bool | None":
    """Deny an approval that was queued but whose card the person never got.

    True when denied, False when that failed, None when there was none.
    """
    withdraw, turn.unshown = turn.unshown, None
    if withdraw is None:
        return None
    try:
        async with asyncio.timeout(2 * REDIS_CALL_SECONDS):
            await withdraw()
    except Exception as exc:  # noqa: BLE001 - it expires by itself
        logger.error("Could not withdraw the unshown approval of session %s: %s", turn.session_id, exc)
        return False
    return True


async def _record_unfinished(turn: _Turn, reason: str) -> None:
    """Store the unfinished turn's steps (#22018). Shielded: a second cancel must not cut the write short."""
    await _withdraw_unshown(turn)
    if turn.on_unfinished is None or turn.stored:
        return
    try:
        await asyncio.shield(turn.on_unfinished(reason))
    except Exception as exc:  # noqa: BLE001 - CancelledError is not an Exception: it still propagates
        logger.error("Could not store the unfinished turn for session %s: %s", turn.session_id, exc, exc_info=True)


async def _drop_own_checkpoint(turn: _Turn) -> None:
    """Never another turn's, and nothing for a turn that did not run."""
    if turn.begun and (turn.owns is None or await turn.owns()):
        await _drop_checkpoint(turn.session_id)


def _say_how_it_ended(turn: _Turn, queue: BoundedEventQueue) -> None:
    if not turn.begun and turn.not_begun_text:
        queue.put_overbound(notice("error", turn.not_begun_text))
    if turn.strays:
        # not "error": the page reads that as "your decision was not applied", and this one is running
        queue.put_overbound(notice("system", STILL_RUNNING_TEXT))


async def _finish_cancelled(turn: _Turn, queue: BoundedEventQueue) -> None:
    turn.ending = True
    logger.info("Chat turn cancelled: session=%s reason=%s", turn.session_id, turn.reason)
    await _record_unfinished(turn, turn.reason)
    await _drop_own_checkpoint(turn)
    _say_how_it_ended(turn, queue)
    queue.put_overbound({"type": "cancelled", "content": CANCELLED_MESSAGE, "metadata": {"reason": turn.reason}})


async def _finish_busy(turn: _Turn, queue: BoundedEventQueue) -> None:
    """The earlier turn did not end in time: this one does not run, and says so."""
    turn.ending = True
    logger.error("Chat turn not started, an earlier one may still be writing: session=%s", turn.session_id)
    await _record_unfinished(turn, REASON_BUSY)
    queue.put_overbound(notice("error", turn.busy_text))


def _failure_outcome(session_id: str, exc: Exception, deadline_expired: bool) -> tuple[str, str]:
    """Log the failure under its own classification and return ``(reason, client message)``."""
    if deadline_expired:
        logger.error("Chat turn timed out: session=%s after %ss", session_id, CHAT_TURN_TIMEOUT_SECONDS)
        return REASON_TIMEOUT, TIMEOUT_MESSAGE
    if isinstance(exc, LlmCallTimeout):
        logger.error("Chat LLM call timed out: session=%s after %s=%ss", session_id, exc.env_name, exc.cap_seconds)
        return REASON_TIMEOUT, TIMEOUT_MESSAGE
    logger.error("Graph execution error: %s", exc, exc_info=True)
    return REASON_ERROR, ERROR_MESSAGE


async def _finish_failed(turn: _Turn, queue: BoundedEventQueue, exc: Exception, deadline_expired: bool) -> None:
    """*deadline_expired*: the turn's own deadline fired; an inner ``TimeoutError`` is just a failure (#21938)."""
    turn.ending = True
    reason, message = _failure_outcome(turn.session_id, exc, deadline_expired)
    await _record_unfinished(turn, reason)
    await _drop_own_checkpoint(turn)
    _say_how_it_ended(turn, queue)
    # Issue #9410: never leak exception details in SSE streams.
    queue.put_overbound({"type": "error", "content": message})


def _is_progress(data: Any) -> bool:
    """True for a whole progress message. A ``streaming`` chunk is LLM token data even when it is typed
    ``thought``/``planning`` (``manager.py`` types reasoning chunks that way), so it is content, never progress."""
    get = data.get if isinstance(data, dict) else lambda key, default=None: getattr(data, key, default)
    metadata = get("metadata", None)
    streaming = isinstance(metadata, dict) and metadata.get("streaming", False)  # non-dict metadata: not streaming
    return get("type", None) in PROGRESS_TYPES and not streaming


def _is_terminal_error(data: Any) -> bool:
    """True for the legacy generator's ``error`` message that ends the turn (``manager.py`` yields it on failure)."""
    return (data.get("type") if isinstance(data, dict) else getattr(data, "type", None)) == "error"


def emit_turn_message(queue: BoundedEventQueue, data: Any) -> None:
    """Queue *data* from a synchronous producer: progress drops oldest, content is never dropped (#23256).

    A synchronous producer (the graph's ``stream_callback``) cannot block, so content is admitted PAST the
    bound by ``put_overbound``; making graph content block is #23269.
    """
    if _is_progress(data):
        queue.put_droppable(data)
    else:
        queue.put_overbound(data)


async def emit_turn_message_async(queue: BoundedEventQueue, data: Any) -> None:
    """Queue *data* from an async producer: progress drops oldest, content blocks the producer, a terminal
    error is admitted past the bound so it is never replaced by the timeout message (#23256)."""
    if _is_progress(data):
        queue.put_droppable(data)
    elif _is_terminal_error(data):
        queue.put_overbound(data)
    else:
        await queue.put(data)


TurnBody = Callable[[BoundedEventQueue], Awaitable[None]]


async def _run_turn(body: TurnBody, queue: BoundedEventQueue, turn: _Turn) -> None:
    """Execute *body* under the turn timeout and signal the end via the queue sentinel."""
    CURRENT_TURN.set(turn)  # this task's own context
    if turn.entered is not None:
        turn.entered.set()
    try:
        async with asyncio.timeout(CHAT_TURN_TIMEOUT_SECONDS) as deadline:
            await _supersede_earlier(turn)
            await turn.slot.take(partial(_local_busy, turn), partial(_end_unclaimed, turn))
            turn.started = True
            async with delivering_withheld_notices(turn.session_id, queue.put_overbound):  # #17820
                await body(queue)
    except ThreadBusy:
        await _finish_busy(turn, queue)
    except asyncio.CancelledError:
        await _finish_cancelled(turn, queue)
        raise
    except Exception as exc:  # noqa: BLE001 - reported to the client, never raised into the consumer
        await _finish_failed(turn, queue, exc, deadline.expired())
    finally:
        turn.ending = True
        try:
            done, withdraw = partial(_REGISTRY.remove, turn), partial(_withdraw_unshown, turn)
            await turn.slot.let_go(turn.strays, turn.on_late, done, withdraw)
        finally:
            queue.put_overbound(None)


async def _settle(task: "asyncio.Task[None]") -> None:
    """Await *task*, absorbing only the cancellation we issued to it ourselves."""
    try:
        await task
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if not task.cancelled() or (current is not None and current.cancelling()):
            raise


async def _stop(turn: _Turn) -> None:
    """Cancel and await the turn's task (the teardown every ending goes through)."""
    task = turn.task
    if task is None:
        return
    if not task.done():
        await _cancel(turn, turn.reason)
    await asyncio.wait([task])  # never a second cancel: a write may be finishing


def _release(turn: _Turn) -> None:
    """Drop the turn once it has ended; one with a write still running is dropped by ``Slot.let_go``."""
    if turn.task is not None and not turn.task.done():
        turn.task.add_done_callback(lambda _: _release(turn))
    elif not turn.strays:
        _REGISTRY.remove(turn)


def _to_message(data: Any) -> Any:
    if hasattr(data, "to_dict"):
        return data
    # Preserve original ID to prevent poll-cycle churn (#1064)
    return WorkflowMessage(
        type=data.get("type", "response"),
        content=data.get("content", ""),
        metadata=data.get("metadata", {}),
        id=data.get("id") or str(uuid.uuid4()),
    )


async def _next_event(queue: BoundedEventQueue) -> Any:
    """The next queued event, or a keepalive when the turn has been silent: waiting for the thread or a write."""
    try:
        async with asyncio.timeout(KEEPALIVE_SECONDS):
            return await queue.get()
    except TimeoutError:
        return dict(KEEPALIVE_EVENT)


async def stream_turn(
    session_id: str,
    body: TurnBody,
    on_unfinished: Callable[[str], Awaitable[None]] | None = None,
    **hooks: Any,
) -> AsyncGenerator[Any, None]:
    """Run *body* as a registered turn and yield what it puts on the queue.

    Leaving the iterator for any reason -- normal end, an error, or the client
    closing the stream -- cancels and awaits the underlying task. The turn also
    listens for a cancel published by another worker (``turn_cancel_bus``).
    *hooks* are further fields of the turn: ``owns``, ``on_late``, ``busy_text`` and what a resume sets.
    """
    queue = BoundedEventQueue(
        TURN_QUEUE_MAX, drop_namespace=DROP_NS_QUEUES, drop_reason=DROP_REASON_TURN_PROGRESS_DROPPED, name="turn queue"
    )
    claim = claimed()
    turn = _Turn(session_id=session_id, on_unfinished=on_unfinished, **hooks)
    if claim is not None:
        turn.order, turn.user = claim.order, claim.user
    turn.entered = asyncio.Event()
    turn.task = asyncio.create_task(_run_turn(body, queue, turn))
    _REGISTRY.add(turn)
    try:
        async with turn_cancel_bus.listening(session_id, cancel_turn):
            turn.listening.set()
            while (data := await _next_event(queue)) is not None:
                yield _to_message(data)
            await _settle(turn.task)
    finally:
        try:
            await _stop(turn)
        finally:
            _release(turn)


def stream_graph_turn(manager, graph, session_id: str, graph_input: Any) -> AsyncGenerator[Any, None]:
    """A LangGraph run as a turn: *graph_input* is the initial state or a resume Command."""
    from .unfinished_turn import (
        NOT_STARTED_TEXT,
        owns_checkpoint,
        previous_turn_id,
        record_note,
        record_unfinished_turn,
        write_notes,
    )

    new_turn = isinstance(graph_input, dict)
    prior: Dict[str, str] = {}  # the turn id the thread carried before this run began (#22018)

    async def keep_message() -> None:
        turn = CURRENT_TURN.get()
        if new_turn and not turn.user_message_stored:
            try:
                await manager._persist_user_message(session_id, graph_input["user_message"], graph_input.get("context"))
            except Exception as exc:  # noqa: BLE001 - the rest of the record is still stored
                logger.error("Could not store the message of session %s: %s", session_id, exc, exc_info=True)

    async def body(queue: BoundedEventQueue) -> None:
        await previous_turn_id(graph, session_id, prior)
        turn = CURRENT_TURN.get()
        if not new_turn:
            turn.turn_id = prior.get("turn_id", "")
        callback = partial(emit_turn_message, queue)
        config = {"configurable": {"thread_id": session_id, "manager": manager, "stream_callback": callback}}
        turn.not_begun = turn.awaiting_approval = False
        result = await graph.ainvoke(graph_input, config=config)
        if result.get("error"):  # the graph gave up, perhaps before it stored the message
            await keep_message()
        # An interrupt (command approval needed) is the turn's last output.
        for intr in result.get("__interrupt__") or []:
            emit_turn_message(queue, intr.value)

    async def unfinished(reason: str) -> None:
        turn = CURRENT_TURN.get()
        own = turn.turn_id
        await keep_message()
        if reason == REASON_BUSY or not turn.begun:  # nothing ran: no checkpoint is read, no step is claimed
            not_run = turn.busy_text if reason == REASON_BUSY else turn.not_begun_text or NOT_STARTED_TEXT
            await record_note(manager, session_id, not_run, "error")
            return
        notes = write_notes(turn.writes, turn.strays)
        before = prior if new_turn else None
        await record_unfinished_turn(manager, graph, session_id, reason, before, own, notes)

    async def owns() -> bool:
        return await owns_checkpoint(graph, session_id, CURRENT_TURN.get().turn_id, prior if new_turn else None)

    # A resume that has not begun is still an approval wait: a new message does not replace it.
    waiting = {} if new_turn else {"awaiting_approval": True, "not_begun_text": NOT_APPLIED_TEXT}
    busy_text = BUSY_TEXT if new_turn else BUSY_RESUME_TEXT
    late = partial(_record_late, manager, session_id)
    return stream_turn(
        session_id, body, unfinished, owns=owns, on_late=late, busy_text=busy_text, not_begun=True, **waiting
    )


async def _record_late(manager: Any, session_id: str, line: str) -> None:
    """A write that outlived its turn's wait has ended."""
    from .unfinished_turn import record_note

    await record_note(manager, session_id, f"Finished after the turn stopped waiting. {line}")


async def failed_turn(manager, session_id: str, error: Exception, collected: list) -> WorkflowMessage:
    """The older path's error message for the turn. A provider refusal is stored after what it *collected* (#23730)."""
    if not isinstance(error, ProviderTurnRefused):
        return manager._create_processing_error_message(session_id, error, collected)
    message = WorkflowMessage(type="error", content=str(error), metadata={"error": True})
    kept = [item for item in collected if item.content]  # not the empty stream markers
    try:
        await manager._persist_workflow_messages(session_id, [*kept, message], [], selected_model="")
    except Exception as exc:  # noqa: BLE001 - the user is still told
        logger.error("Failed to persist a refused turn for session %s: %s", session_id, exc, exc_info=True)
    return message


def stream_legacy_turn(manager, session_id: str, message: str, context: Any) -> AsyncGenerator[Any, None]:
    """The pre-LangGraph fallback as a turn, so it is as cancellable and bounded as the graph path."""
    from .unfinished_turn import NOT_STARTED_TEXT, record_ending, record_note, write_notes

    async def body(queue: BoundedEventQueue) -> None:
        async with aclosing(manager._process_message_stream_legacy(session_id, message, context)) as stream:
            async for msg in stream:
                await emit_turn_message_async(queue, msg)

    async def unfinished(reason: str) -> None:
        turn = CURRENT_TURN.get()
        if not turn.user_message_stored:
            await manager._persist_user_message(session_id, message, context)
        if reason == REASON_BUSY or not turn.started:
            not_run = turn.busy_text if reason == REASON_BUSY else NOT_STARTED_TEXT
            await record_note(manager, session_id, not_run, "error")
            return
        await record_ending(manager, session_id, reason, write_notes(turn.writes, turn.strays))

    async def owns() -> bool:
        return False  # this path has no checkpoint: the thread's is some other turn's

    return stream_turn(session_id, body, unfinished, owns=owns, on_late=partial(_record_late, manager, session_id))
