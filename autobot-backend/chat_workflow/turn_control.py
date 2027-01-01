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
* each ending is logged with its reason, so a cancellation is distinguishable
  from a completion and from a failure.
"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass, field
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
from .persisted_metadata import TURN_FINAL_KEY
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
#: ``await emit_turn_message_async`` blocks the producer. Both the legacy generator and the graph's awaitable
#: ``stream_callback`` (#23269) emit through it, so graph content waits for room too.
#: Terminal and closing messages and the end sentinel are always admitted, and so are the #17820 withheld-content
#: notices, whose synchronous listener cannot wait: one per source kind and reason in a turn.
#: Streaming chunks are content, whatever their type.
TURN_QUEUE_MAX = env_int_clamped("AUTOBOT_CHAT_TURN_QUEUE_MAX", 2000, 1, 1_000_000)
PROGRESS_TYPES = frozenset({"thought", "planning", "debug", "utility", "progress"})
REASON_DISCONNECT = "client_disconnect"
REASON_CLIENT_CANCEL = "client_cancel"
REASON_TIMEOUT = "timeout"
REASON_ERROR = "error"
CANCELLED_MESSAGE = "Generation stopped."
TIMEOUT_MESSAGE = "The model is taking too long to respond. Please try again."
ERROR_MESSAGE = "An unexpected error occurred. Please try again."


@dataclass
class _Turn:
    """One running turn: its task and why it was (or will be) cancelled."""

    session_id: str
    task: "asyncio.Task[None] | None" = None
    reason: str = REASON_DISCONNECT
    #: Stores what the turn ran when it ends unfinished (#22018); takes the ending's reason.
    on_unfinished: "Callable[[str], Awaitable[None]] | None" = None


@dataclass
class _Registry:
    turns: Dict[str, list] = field(default_factory=dict)

    def add(self, turn: _Turn) -> None:
        self.turns.setdefault(turn.session_id, []).append(turn)

    def remove(self, turn: _Turn) -> None:
        live = self.turns.get(turn.session_id, [])
        if turn in live:
            live.remove(turn)
        if not live:
            self.turns.pop(turn.session_id, None)


_REGISTRY = _Registry()


def has_active_turn(session_id: str) -> bool:
    """True while a graph turn for *session_id* is running in this process."""
    return bool(_REGISTRY.turns.get(session_id))


async def cancel_turn(session_id: str, reason: str = REASON_CLIENT_CANCEL) -> int:
    """Cancel every running turn of *session_id* and wait for the teardown.

    Returns how many turns were cancelled; 0 means there was nothing to cancel
    (idempotent -- a second call after the first is a clean no-op).
    """
    turns = [t for t in _REGISTRY.turns.get(session_id, []) if t.task is not None and not t.task.done()]
    for turn in turns:
        turn.reason = reason
        turn.task.cancel()
    if turns:
        await asyncio.gather(*(t.task for t in turns), return_exceptions=True)
    return len(turns)


async def _drop_checkpoint(session_id: str) -> None:
    """Issue #1475: a half-run checkpoint would poison the session's next turn."""
    from .graph import delete_thread_checkpoints

    try:
        await delete_thread_checkpoints(session_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Could not drop checkpoint for session %s: %s", session_id, exc)


async def _record_unfinished(turn: _Turn, reason: str) -> None:
    """Store the unfinished turn's steps (#22018). Shielded: a second cancel must not cut the write short."""
    if turn.on_unfinished is None:
        return
    try:
        await asyncio.shield(turn.on_unfinished(reason))
    except Exception as exc:  # noqa: BLE001 - CancelledError is not an Exception: it still propagates
        logger.error("Could not store the unfinished turn for session %s: %s", turn.session_id, exc, exc_info=True)


async def _finish_cancelled(turn: _Turn, queue: BoundedEventQueue) -> None:
    logger.info("Chat turn cancelled: session=%s reason=%s", turn.session_id, turn.reason)
    await _record_unfinished(turn, turn.reason)
    await _drop_checkpoint(turn.session_id)
    queue.put_terminal({"type": "cancelled", "content": CANCELLED_MESSAGE, "metadata": {"reason": turn.reason}})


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
    reason, message = _failure_outcome(turn.session_id, exc, deadline_expired)
    await _record_unfinished(turn, reason)
    await _drop_checkpoint(turn.session_id)
    # Issue #9410: never leak exception details in SSE streams.
    queue.put_terminal({"type": "error", "content": message})


def final_error_message(content: str) -> dict:
    """The graph path's turn-ending ``error`` item. A tool failure, or any error the turn continues past, is not one."""
    return {"type": "error", "content": content, "metadata": {TURN_FINAL_KEY: True}}


def closing_message(message: WorkflowMessage) -> WorkflowMessage:
    """Mark *message* as the turn's last, sent after its record is stored (#23269).

    Waiting for room there would let a cancel or the deadline interrupt ``persist_conversation``, and
    ``record_unfinished_turn`` would then store the whole turn a second time.
    """
    message.metadata = {**(message.metadata or {}), TURN_FINAL_KEY: True}
    return message


def _is_progress(data: Any) -> bool:
    """True for a whole progress message. A ``streaming`` chunk is LLM token data even when it is typed
    ``thought``/``planning`` (``manager.py`` types reasoning chunks that way), so it is content, never progress."""
    get = data.get if isinstance(data, dict) else lambda key, default=None: getattr(data, key, default)
    metadata = get("metadata", None)
    streaming = isinstance(metadata, dict) and metadata.get("streaming", False)  # non-dict metadata: not streaming
    return get("type", None) in PROGRESS_TYPES and not streaming


def _closes_turn(data: Any) -> bool:
    """True only for an item explicitly marked ``metadata[TURN_FINAL_KEY]``.

    ``type == "error"`` alone does not close a turn: tool-dispatch and tool-handler failures stream ``error`` items
    repeatedly inside one turn, so they take the bounded ``put`` and wait for room (#23269).
    """
    get = data.get if isinstance(data, dict) else lambda key, default=None: getattr(data, key, default)
    metadata = get("metadata", None)
    return isinstance(metadata, dict) and metadata.get(TURN_FINAL_KEY, False) is True


async def emit_turn_message_async(queue: BoundedEventQueue, data: Any) -> None:
    """Queue *data*: progress drops oldest, content blocks the producer (the legacy generator and the graph's
    awaitable ``stream_callback`` both come through here), an item that closes the turn is admitted past the bound,
    so a final error is never replaced by the timeout message (#23256)."""
    if _is_progress(data):
        queue.put_droppable(data)
    elif _closes_turn(data):
        queue.put_terminal(data)
    else:
        await queue.put(data)


TurnBody = Callable[[BoundedEventQueue], Awaitable[None]]


async def _run_turn(body: TurnBody, queue: BoundedEventQueue, turn: _Turn) -> None:
    """Execute *body* under the turn timeout and signal the end via the queue sentinel."""
    try:
        async with asyncio.timeout(CHAT_TURN_TIMEOUT_SECONDS) as deadline:
            async with delivering_withheld_notices(turn.session_id, queue.put_overbound):  # #17820
                await body(queue)
    except asyncio.CancelledError:
        await _finish_cancelled(turn, queue)
        raise
    except Exception as exc:  # noqa: BLE001 - reported to the client, never raised into the consumer
        await _finish_failed(turn, queue, exc, deadline.expired())
    finally:
        queue.put_terminal(None)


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
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)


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


async def stream_turn(
    session_id: str, body: TurnBody, on_unfinished: Callable[[str], Awaitable[None]] | None = None
) -> AsyncGenerator[Any, None]:
    """Run *body* as a registered turn and yield what it puts on the queue.

    Leaving the iterator for any reason -- normal end, an error, or the client
    closing the stream -- cancels and awaits the underlying task. The turn also
    listens for a cancel published by another worker (``turn_cancel_bus``).
    """
    queue = BoundedEventQueue(
        TURN_QUEUE_MAX, drop_namespace=DROP_NS_QUEUES, drop_reason=DROP_REASON_TURN_PROGRESS_DROPPED, name="turn queue"
    )
    turn = _Turn(session_id=session_id, on_unfinished=on_unfinished)
    turn.task = asyncio.create_task(_run_turn(body, queue, turn))
    _REGISTRY.add(turn)
    try:
        async with turn_cancel_bus.listening(session_id, cancel_turn):
            while (data := await queue.get()) is not None:
                yield _to_message(data)
            await _settle(turn.task)
    finally:
        try:
            await _stop(turn)
        finally:
            _REGISTRY.remove(turn)


def stream_graph_turn(manager, graph, session_id: str, graph_input: Any) -> AsyncGenerator[Any, None]:
    """A LangGraph run as a turn: *graph_input* is the initial state or a resume Command."""
    from .unfinished_turn import previous_turn_id, record_unfinished_turn

    new_turn = isinstance(graph_input, dict)
    prior: Dict[str, str] = {}  # the turn id the thread carried before a NEW turn began (#22018)

    async def body(queue: BoundedEventQueue) -> None:
        if new_turn:
            await previous_turn_id(graph, session_id, prior)
        callback = partial(emit_turn_message_async, queue)  # awaitable: graph content blocks like legacy (#23269)
        config = {"configurable": {"thread_id": session_id, "manager": manager, "stream_callback": callback}}
        result = await graph.ainvoke(graph_input, config=config)
        # An interrupt (command approval needed) is the turn's last output.
        for intr in result.get("__interrupt__") or []:
            await emit_turn_message_async(queue, intr.value)

    def unfinished(reason: str) -> Awaitable[None]:
        return record_unfinished_turn(manager, graph, session_id, reason, prior if new_turn else None)

    return stream_turn(session_id, body, unfinished)


async def failed_turn(manager, session_id: str, error: Exception, collected: list) -> WorkflowMessage:
    """The older path's error message for the turn. A provider refusal is stored after what it *collected* (#23730)."""
    if not isinstance(error, ProviderTurnRefused):
        return manager._create_processing_error_message(session_id, error, collected)
    message = WorkflowMessage(type="error", content=str(error), metadata={"error": True, TURN_FINAL_KEY: True})
    kept = [item for item in collected if item.content]  # not the empty stream markers
    try:
        await manager._persist_workflow_messages(session_id, [*kept, message], [], selected_model="")
    except Exception as exc:  # noqa: BLE001 - the user is still told
        logger.error("Failed to persist a refused turn for session %s: %s", session_id, exc, exc_info=True)
    return message


def stream_legacy_turn(manager, session_id: str, message: str, context: Any) -> AsyncGenerator[Any, None]:
    """The pre-LangGraph fallback as a turn, so it is as cancellable and bounded as the graph path."""

    async def body(queue: BoundedEventQueue) -> None:
        async with aclosing(manager._process_message_stream_legacy(session_id, message, context)) as stream:
            async for msg in stream:
                await emit_turn_message_async(queue, msg)

    return stream_turn(session_id, body)
