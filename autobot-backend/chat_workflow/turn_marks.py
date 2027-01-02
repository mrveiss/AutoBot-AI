# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a chat turn says about itself, and what a cancel must leave alone (#16805).

* A request **claims** its place in a chat when it is accepted: a new message replaces the earlier turns of the
  same chat and the same user, and no others. With sign-in switched off every request is the same user, so a new
  message replaces any earlier turn of that chat, whoever typed it.
* A **write** that has begun is let finish (:func:`finish_write`); the cancel takes effect right after it, so the
  turn takes no new step and says nothing more. Reads and model calls are cut off where they are. The wait has a
  limit, ``AUTOBOT_CHAT_TURN_WRITE_WAIT_SECONDS``: past it the write is NOT cancelled, it goes on by itself, the
  turn keeps the thread until it ends (``turn_control``) and its outcome is then added to the chat.
* A turn **waiting for an approval** is not replaced.

Imports nothing from the turn's own modules, so any tool handler can use it.
"""

from __future__ import annotations

import asyncio
import functools
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, TypeVar

from redis.exceptions import RedisError

from autobot_shared.env_utils import env_float_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.secret_redaction import redact_text
from autobot_shared.ssot_constants import TTL_10_MINUTES

logger = get_logger(__name__)

#: How long a cancelled turn waits for a write that has begun. The default is above the limits the tools carry
#: themselves: an agent command 30s (``AUTOBOT_AGENT_COMMAND_TIMEOUT_S``), a browser action 60s
#: (``AUTOBOT_BROWSER_VM_REQUEST_TIMEOUT_S``), an MCP bridge call 30s.
WRITE_WAIT_SECONDS: float = env_float_clamped(
    "AUTOBOT_CHAT_TURN_WRITE_WAIT_SECONDS", default=90.0, positive_finite=True
)

#: The longest one Redis call made for a turn may take. The client's own socket limit is 5s per attempt and it
#: retries, and building the client can spend far longer.
REDIS_CALL_SECONDS = 5.0

#: The newest message of a chat, remembered for a turn that has not started yet.
_LATEST_PREFIX = "autobot:chat:turn-latest:"
_LATEST_MEMBER = "latest"

T = TypeVar("T")


@dataclass(frozen=True)
class TurnClaim:
    """One accepted request: when it arrived, who sent it, and whether it carries a new message."""

    order: int
    user: str
    new_message: bool


_CLAIM: ContextVar["TurnClaim | None"] = ContextVar("chat_turn_claim", default=None)
#: The running turn (``turn_control._Turn``); tasks the turn starts inherit it.
CURRENT_TURN: ContextVar[Any] = ContextVar("chat_current_turn", default=None)


def now_order() -> int:
    """The place of a request in time: microseconds, which a sorted-set score holds exactly."""
    return time.time_ns() // 1000


def turn_user(current_user: dict | None) -> str:
    """Who a request is from, as turns are told apart. ``""`` when it cannot be said."""
    return str((current_user or {}).get("username") or (current_user or {}).get("user_id") or "")


def _latest_key(session_id: str, user: str) -> str:
    return f"{_LATEST_PREFIX}{session_id}:{user}"


async def claim_turn(session_id: str, current_user: dict | None, new_message: bool = True) -> None:
    """Called by the route that accepts the request, before the turn starts.

    A new message replaces the earlier turns of this chat sent by the same user. With sign-in switched off
    everybody is the same user, so there it replaces any earlier turn of the chat.
    """
    claim = TurnClaim(now_order(), turn_user(current_user), new_message)
    _CLAIM.set(claim)
    if not (new_message and claim.user):
        return
    try:
        async with asyncio.timeout(REDIS_CALL_SECONDS):
            redis = await get_async_redis_client(database="main")
            if redis is not None:
                key = _latest_key(session_id, claim.user)
                # GT: an older request that gets here late never takes the newer one's place, atomically
                await redis.zadd(key, {_LATEST_MEMBER: claim.order}, gt=True)
                await redis.expire(key, TTL_10_MINUTES)
    except (RedisError, OSError) as exc:  # OSError covers the timeout. The send goes on without the record
        logger.warning("Could not record the newest message of session %s: %s", session_id, exc)


def claimed() -> "TurnClaim | None":
    return _CLAIM.get()


async def newer_message_accepted(session_id: str, claim: TurnClaim) -> bool:
    """True when a later message of this chat and user was accepted before this turn could start."""
    try:
        async with asyncio.timeout(REDIS_CALL_SECONDS):
            redis = await get_async_redis_client(database="main")
            key = _latest_key(session_id, claim.user)
            latest = None if redis is None else await redis.zscore(key, _LATEST_MEMBER)
        return latest is not None and int(latest) > claim.order
    except (RedisError, OSError) as exc:
        logger.warning("Could not read the newest message of session %s: %s", session_id, exc)
        return False


def mark_turn(name: str, value: Any = True) -> None:
    """Set one of the running turn's fields, if there is a running turn."""
    turn = CURRENT_TURN.get()
    if turn is not None:
        setattr(turn, name, value)


def own_turn_id() -> str:
    """The id of the running turn's checkpoint, made on first use (#21904, #16805)."""
    turn = CURRENT_TURN.get()
    if turn is None:
        return str(uuid.uuid4())
    if not getattr(turn, "ending", False):  # a teardown's writes must not give the turn an id after the fact
        turn.turn_id = turn.turn_id or str(uuid.uuid4())
    return turn.turn_id


#: Results that say the call was turned away before anything ran.
_REFUSED = frozenset(
    "pending_approval approval_required pending_delegation gated blocked denied denied_by_user "
    "rejected ast_rejected schema_error forbidden refused".split()
)
#: Results that say it ran and failed. Any other status is the tool's own word for what it did.
_FAILED = frozenset({"error", "failed", "failure", "cancelled", "canceled", "interrupted"})
_HELD = frozenset({"pending_approval", "approval_required"})


def awaits_approval(task: "asyncio.Future[Any]") -> bool:
    """True when a finished write did not run because it is held for an approval."""
    if task.cancelled() or task.exception() is not None or not isinstance(task.result(), dict):
        return False
    nested = task.result().get("result")
    return task.result().get("status") in _HELD or (isinstance(nested, dict) and nested.get("status") in _HELD)


def _refused(result: dict) -> bool:
    nested = result.get("result")
    if isinstance(nested, dict) and nested.get("status") in _REFUSED:
        return True
    unrouted = result.get("success") is False and "bridge" in result and result["bridge"] is None
    return result.get("status") in _REFUSED or unrouted


def write_turn_report(task: "asyncio.Future[Any]", what: str) -> "str | None":
    """One line about a finished write: carried out, or only attempted; None when nothing ran."""
    unknown = f"Attempted, did not report success: {what}"
    if task.cancelled() or task.exception() is not None:
        return unknown
    result = task.result()
    if not isinstance(result, dict):
        return f"Carried out: {what} (done)"
    if _refused(result):
        return None
    if result.get("return_code") is not None:
        return f"Carried out: {what} (exit code {result['return_code']})"
    status = result.get("status")
    if status in _FAILED or result.get("success") is False:
        return unknown
    return f"Carried out: {what} ({status or 'done'})"


def _note_write(task: "asyncio.Future[Any]", what: "str | None") -> None:
    """Keep a finished write on the turn, so a turn that ends unfinished can still report it."""
    turn = CURRENT_TURN.get()
    line = write_turn_report(task, redact_text(what)) if what else None
    if turn is not None and line is not None:
        turn.writes.append(line)


async def _wait_out(task: "asyncio.Future[Any]", what: "str | None") -> None:
    """After a cancel: give the write until the limit, then leave it running and hand it to the turn."""
    loop = asyncio.get_running_loop()
    until = loop.time() + WRITE_WAIT_SECONDS
    while not task.done() and (left := until - loop.time()) > 0:
        try:
            await asyncio.wait({task}, timeout=left)  # wait() never cancels what it waits on
        except asyncio.CancelledError:
            logger.info("Cancelled again while a write is finishing; the first cancel is raised after it")
    if task.done():
        if not task.cancelled() and task.exception() is not None:
            logger.error("A write failed while its turn was being cancelled: %s", task.exception())
        _note_write(task, what)
        return
    logger.error(
        "A write is still running %ss after its turn was cancelled (AUTOBOT_CHAT_TURN_WRITE_WAIT_SECONDS): %s",
        WRITE_WAIT_SECONDS,
        redact_text(what or "a chat history write"),
    )
    turn = CURRENT_TURN.get()
    if turn is not None:
        turn.strays.append((task, redact_text(what or "a chat history write")))


async def finish_write(work: Awaitable[T], what: "str | None" = "a write") -> T:
    """Await *work* to its end even when the turn is cancelled meanwhile, then raise that cancel.

    *what* names the write for the chat's record; None for a write that is itself that record.
    """
    task = asyncio.ensure_future(work)
    try:
        await asyncio.wait({task})
    except asyncio.CancelledError:
        await _wait_out(task, what)
        raise
    _note_write(task, what)
    return task.result()


async def finish_write_if(writes: Any, work: Awaitable[T], what: str) -> T:
    """:func:`finish_write` only when this call *writes*; a read is cut off where it is."""
    return await (finish_write(work, what) if writes else work)


def write_finishes(name: "Callable[..., str] | None") -> Callable[[Callable[..., Awaitable[T]]], Any]:
    """Every call goes through finish_write(); *name* gets the call's arguments and says what was written."""

    def decorate(write: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
        @functools.wraps(write)
        async def finished(*args: Any, **kwargs: Any) -> T:
            return await finish_write(write(*args, **kwargs), name(*args, **kwargs) if name else None)

        return finished

    return decorate


async def keep_turn(write: Awaitable[T]) -> T:
    """Write the turn's record to its end and mark the turn stored: nothing of it is unfinished then."""

    async def run() -> T:
        result = await write
        mark_turn("stored")
        return result

    return await finish_write(run(), None)


def stores_turn(persist: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
    """:func:`keep_turn` around a method that stores a whole turn."""

    @functools.wraps(persist)
    async def stored(*args: Any, **kwargs: Any) -> T:
        return await keep_turn(persist(*args, **kwargs))

    return stored


def records_results(node: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
    """A graph node that returns has put its writes' results in the state: forget the separate notes."""

    @functools.wraps(node)
    async def recorded(*args: Any, **kwargs: Any) -> T:
        result = await node(*args, **kwargs)
        turn = CURRENT_TURN.get()
        if turn is not None:
            turn.writes.clear()
        return result

    return recorded
