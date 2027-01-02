# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Where a cross-language analysis run lives between processes (#22612).

The analysis is a Celery task. Any API worker can be asked to start it or to report on it, so nothing
here is held in a process:

* **claim** -- the scope ``queue:cross-language.{source_id}`` in the one claim registry
  (``coordination.work_claims``) is held by the task running for a source, which is what stops a
  second analysis. It is short until the task is enqueued, then covers the wait for a worker; the task
  renews it while it runs and releases it when it ends. A dead process stops renewing, so the claim
  expires; a holder whose task has already ended is released by the next request.
* **record** -- ``cross_language_task:record:{task_id}`` names the source a task belongs to, so a status
  request cannot read another source's task.
* **result** -- the task's own Celery result, found through the shared ``latest_task_id`` pointer,
  which is written only after a successful run's result is stored. A ``:published`` mark beside the
  record says that the pointer was written.
"""

import asyncio
import contextlib
import threading
import uuid
from typing import Any, AsyncIterator, Dict, Iterator, Tuple

from celery import states

from api.source_scope import source_scoped_prefix
from autobot_shared.coordination.work_claims import (
    ClaimConflict,
    ClaimMode,
    list_claims,
    release_scope,
    renew,
    try_acquire,
)
from autobot_shared.coordination.work_claims_sync import renew_sync, try_acquire_sync
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.ssot_constants import TTL_1_HOUR, TTL_24_HOURS
from utils.celery_task_status import (
    capped_to_result_life,
    celery_result_to_status,
    get_latest_task_result,
    read_latest_task_result,
    store_latest_task_id,
    task_result,
)

logger = get_logger(__name__)

RESULT_PREFIX = "cross_language_task:"
_CLAIM_AGENT = "cross-language-analysis"
_CLAIM_INTENT = "cross-language analysis run"

#: How long a claim outlives its last renewal, and how long it lasts before its task is enqueued.
LEASE_SECONDS = env_int_clamped("AUTOBOT_CROSS_LANGUAGE_LEASE_SECONDS", 120, min_v=20, max_v=TTL_1_HOUR)
#: How long a task may wait for a worker. The worker discards an older one, so a replaced task never runs late.
QUEUE_SECONDS = env_int_clamped("AUTOBOT_CROSS_LANGUAGE_QUEUE_SECONDS", TTL_1_HOUR, min_v=60, max_v=TTL_24_HOURS)
_RENEWALS_PER_LEASE = 4

#: Bound on one whole run (scan plus model calls), so a hung one cannot stay "running". Its own limit: the
#: request-sized TIMEOUT_TASK_ANALYSIS would fail every run of a big source, for ever.
RUN_TIMEOUT_SECONDS = env_int_clamped(
    "AUTOBOT_CROSS_LANGUAGE_TIMEOUT_SECONDS", TTL_1_HOUR, min_v=60, max_v=6 * TTL_1_HOUR
)

#: Bound on the semantic step alone: when it expires, the other findings are kept.
SEMANTIC_TIMEOUT_SECONDS = env_int_clamped(
    "AUTOBOT_CROSS_LANGUAGE_SEMANTIC_SECONDS", RUN_TIMEOUT_SECONDS // 2, min_v=10, max_v=RUN_TIMEOUT_SECONDS * 3 // 4
)
#: How long a result pointer and the last outcome are kept; cut to Celery's result life where they are written.
RESULT_SECONDS = env_int_clamped(
    "AUTOBOT_CROSS_LANGUAGE_RESULT_SECONDS", TTL_24_HOURS, min_v=60, max_v=30 * TTL_24_HOURS
)
#: A task's record and published mark outlast its wait for a worker and its run.
RECORD_SECONDS = QUEUE_SECONDS + RUN_TIMEOUT_SECONDS + TTL_1_HOUR

#: The only words a client is told about a failed run; the cause is in the worker log.
FAILED_MESSAGE = "Cross-language analysis failed"
TIMED_OUT_MESSAGE = "Cross-language analysis timed out"


class RunStoreUnavailable(RuntimeError):
    """Redis or the result backend cannot be reached, so no run can be claimed or looked up."""


@contextlib.contextmanager
def _store_errors(failure: str) -> Iterator[None]:
    """Any failure of the block is logged and raised as :class:`RunStoreUnavailable`."""
    try:
        yield
    except RunStoreUnavailable:
        raise
    except Exception as exc:
        logger.error("Cross-language run store: %s: %s", failure, type(exc).__name__)
        raise RunStoreUnavailable(failure) from exc


def _scope(source_id: str) -> str:
    if not source_id:
        raise ValueError("a cross-language run claim requires a source_id (#20513)")
    return f"queue:cross-language.{source_id}"


def _record_key(task_id: str) -> str:
    return f"{RESULT_PREFIX}record:{task_id}"


def _published_key(task_id: str) -> str:
    return f"{_record_key(task_id)}:published"


async def _redis():
    redis = await get_async_redis_client(database="analytics")
    if redis is None:
        raise RunStoreUnavailable("analytics Redis is unavailable")
    return redis


async def _take(source_id: str, task_id: str, ttl_s: int):
    return await try_acquire(
        _scope(source_id), agent_id=_CLAIM_AGENT, task_id=task_id, intent=_CLAIM_INTENT, ttl_s=ttl_s
    )


async def _state(task_id: str) -> str:
    return await asyncio.to_thread(lambda: task_result(task_id).state)


async def _is_over(source_id: str, task_id: str) -> bool:
    """True once *task_id* will not touch the source again.

    A failed or revoked task is. A successful one still publishes after its result is stored, so it is
    over only once it left its published mark or noted its outcome; without either, its claim expires.
    """
    state = await _state(task_id)
    if state != states.SUCCESS:
        return state in states.READY_STATES
    if await (await _redis()).get(_published_key(task_id)):
        return True
    return await _run_state(source_id) in ("completed", "failed", "timed_out")


async def claim_analysis(source_id: str) -> Tuple[str, bool]:
    """``(task_id, True)`` for a new claim, or ``(the running task's id, False)``."""
    task_id = str(uuid.uuid4())
    try:
        # The record first: whoever sees the claim must be able to look the task up.
        await (await _redis()).set(_record_key(task_id), source_id, ex=RECORD_SECONDS)
        outcome = await _take(source_id, task_id, LEASE_SECONDS)
        if isinstance(outcome, ClaimConflict) and await _is_over(source_id, outcome.holder.task_id):
            # Its task ended without giving the claim back (killed, revoked, or the release failed).
            await release_analysis(source_id, outcome.holder.task_id)
            outcome = await _take(source_id, task_id, LEASE_SECONDS)
    except Exception as exc:
        logger.error("Cross-language run not claimed: %s", type(exc).__name__)
        raise RunStoreUnavailable("the run could not be claimed") from exc
    if isinstance(outcome, ClaimConflict):
        return outcome.holder.task_id, False
    await _note_run_state(source_id, "started")
    return task_id, True


async def analysis_holder(source_id: str) -> "str | None":
    """The task holding *source_id*'s claim, or None."""
    scope = _scope(source_id)
    try:
        claims = await list_claims("queue")
    except Exception as exc:
        logger.warning("Cross-language claims unreadable: %s", type(exc).__name__)
        raise RunStoreUnavailable("the claim registry could not be read") from exc
    return next((claim.task_id for claim in claims if claim.scope == scope), None)


async def release_analysis(source_id: str, task_id: str) -> None:
    """Drop the claim if *task_id* still holds it. A failure is logged; the claim then expires."""
    try:
        await release_scope(_scope(source_id), agent_id=_CLAIM_AGENT, task_id=task_id)
    except Exception as exc:
        logger.warning("Cross-language claim not released, it will expire: %s", type(exc).__name__)


async def abandon_analysis(source_id: str, task_id: str) -> None:
    """A claimed run that was not enqueued: it failed, and the source is free again."""
    await note_run_outcome(source_id, False)
    await release_analysis(source_id, task_id)


async def _extend(source_id: str, task_id: str, ttl_s: int) -> bool:
    return await renew(_scope(source_id), agent_id=_CLAIM_AGENT, task_id=task_id, ttl_s=ttl_s)


async def keep_queued(source_id: str, task_id: str) -> None:
    """Hold the claim for as long as the enqueued task may wait. A failure leaves the short claim.

    A task that already started keeps its own short lease, so a dead one frees the source soon.
    """
    try:
        if await _state(task_id) != states.PENDING:
            return
        await _extend(source_id, task_id, QUEUE_SECONDS)
        if await _state(task_id) != states.PENDING:  # it started while the claim was being extended
            await _extend(source_id, task_id, LEASE_SECONDS)
    except Exception as exc:
        logger.warning("Cross-language claim not extended for the queue: %s", type(exc).__name__)


async def hold_analysis(source_id: str, task_id: str) -> bool:
    """Start the running claim. False when another run took the source while this one was queued."""
    if await _extend(source_id, task_id, LEASE_SECONDS):
        return True
    return not isinstance(await _take(source_id, task_id, LEASE_SECONDS), ClaimConflict)


def _retake(source_id: str, task_id: str) -> None:
    """Claim the source again for a run whose claim expired under it (Redis stalled past the lease)."""
    outcome = try_acquire_sync(
        _scope(source_id),
        agent_id=_CLAIM_AGENT,
        task_id=task_id,
        mode=ClaimMode.EXCLUSIVE,
        intent=_CLAIM_INTENT,
        ttl_s=LEASE_SECONDS,
    )
    if isinstance(outcome, ClaimConflict):
        logger.error("Cross-language task %s lost its claim to task %s", task_id, outcome.holder.task_id)


def _renew_until(stopped: threading.Event, source_id: str, task_id: str) -> None:
    """Renew the claim until *stopped*. A missed renewal is retried on the next turn."""
    while not stopped.wait(LEASE_SECONDS / _RENEWALS_PER_LEASE):
        try:
            held = renew_sync(_scope(source_id), agent_id=_CLAIM_AGENT, task_id=task_id, ttl_s=LEASE_SECONDS)
            if not held and not stopped.is_set():
                _retake(source_id, task_id)
        except Exception as exc:
            logger.warning("Cross-language claim renewal failed: %s", type(exc).__name__)


@contextlib.asynccontextmanager
async def renewing_claim(source_id: str, task_id: str) -> AsyncIterator[None]:
    """Keep the claim alive for the block, from a thread of its own.

    Not from the event loop: parts of the detector are plain CPU and file work inside ``async def``, and a
    renewal waiting behind them could miss the lease, freeing the source under a live run.
    """
    stopped = threading.Event()
    renewer = threading.Thread(
        target=_renew_until, args=(stopped, source_id, task_id), name="cross-language-claim", daemon=True
    )
    renewer.start()
    try:
        yield
    finally:
        stopped.set()
        # Waited for, so a renewal in flight cannot take the claim again after it was released.
        await asyncio.to_thread(renewer.join, LEASE_SECONDS / _RENEWALS_PER_LEASE)


async def publish_result(source_id: str, task_id: str) -> bool:
    """Make *task_id*'s stored result the one the read routes serve for *source_id*.

    False, and logged, when that could not be written: the status route then reports the run as failed.
    """
    try:
        prefix = source_scoped_prefix(RESULT_PREFIX, source_id)
        if await store_latest_task_id(prefix, task_id, RESULT_SECONDS):
            await (await _redis()).set(_published_key(task_id), source_id, ex=RECORD_SECONDS)
            return True
    except Exception as exc:
        logger.error("Cross-language result of task %s not marked: %s", task_id, type(exc).__name__)
    logger.error("Cross-language result of task %s was not published for %s", task_id, source_id)
    return False


def _outcome_key(source_id: str) -> str:
    return f"{source_scoped_prefix(RESULT_PREFIX, source_id)}last_outcome"


async def _note_run_state(source_id: str, state: str) -> None:
    ttl_s = capped_to_result_life(RESULT_SECONDS)
    if state == "started":
        ttl_s = max(ttl_s, RECORD_SECONDS)  # a killed run is told apart for as long as its record lives
    try:
        await (await _redis()).set(_outcome_key(source_id), state, ex=ttl_s)
    except Exception as exc:
        logger.warning("Cross-language run state not noted: %s", type(exc).__name__)


async def _run_state(source_id: str) -> "str | None":
    return decode_redis_value(await (await _redis()).get(_outcome_key(source_id)))


async def note_run_outcome(source_id: str, succeeded: bool, *, timed_out: bool = False) -> None:
    """Note how *source_id*'s last run ended, for the report (#24520). A failure to note it is logged."""
    problem = "timed_out" if timed_out else "failed"
    await _note_run_state(source_id, "completed" if succeeded else problem)


async def last_run_problem(source_id: str) -> "str | None":
    """``failed``, ``timed_out``, ``unfinished`` or None for the last run of *source_id*.

    ``unfinished``: it was started, noted no end and holds no claim any more (killed, over its hard
    limit, revoked, or expired in the queue).
    """
    state = await _run_state(source_id)
    if state == "started" and await analysis_holder(source_id) is None:
        state = await _run_state(source_id)  # a run that just ended noted its end before releasing
        if state == "started":
            return "unfinished"
    return state if state in ("failed", "timed_out") else None


async def latest_analysis(source_id: str, *, strict: bool = False) -> "Dict[str, Any] | None":
    """The ``to_dict()`` of the last successful analysis of *source_id*, or None.

    With *strict*, a result that cannot be read raises instead of reading as none.
    """
    read = read_latest_task_result if strict else get_latest_task_result
    latest = await read(source_scoped_prefix(RESULT_PREFIX, source_id))
    return latest.get("result") if latest else None


async def clear_latest(source_id: str) -> None:
    """Stop serving *source_id*'s last analysis (the clear-cache route)."""
    with _store_errors("the stored result could not be cleared"):
        redis = await _redis()
        await redis.delete(f"{source_scoped_prefix(RESULT_PREFIX, source_id)}latest_task_id")


async def analysis_status(task_id: str, source_id: str) -> Dict[str, Any]:
    """``running`` | ``completed`` | ``failed`` | ``unknown`` for a task of *source_id*.

    ``unknown`` covers a task that never existed, expired, belongs to another source, or whose
    process died: none of them will ever finish.
    """
    with _store_errors("the run status could not be read"):
        return await _read_status(task_id, source_id)


async def _read_status(task_id: str, source_id: str) -> Dict[str, Any]:
    """The body of :func:`analysis_status`."""
    redis = await _redis()
    if decode_redis_value(await redis.get(_record_key(task_id))) != source_id:
        return {"task_id": task_id, "status": "unknown"}
    # The claim BEFORE the state: the task releases it only after its result is stored, so a claim
    # found gone here is followed by a final state, never by a still-"running" one.
    held = await analysis_holder(source_id) == task_id
    task = await asyncio.to_thread(lambda: celery_result_to_status(task_result(task_id)))
    if task["status"] == "completed":
        # Read after the claim, like the state: a released claim means publishing was already tried.
        if await redis.get(_published_key(task_id)):
            return {"task_id": task_id, "status": "completed"}
        if held:
            return {"task_id": task_id, "status": "running", "stage": "analyzing"}
        logger.error("Cross-language task %s finished but its result was never published", task_id)
        return {"task_id": task_id, "status": "failed", "error": FAILED_MESSAGE, "reason": None}
    if task["status"] == "failed":
        timed_out = task["error"] == TIMED_OUT_MESSAGE
        return {
            "task_id": task_id,
            "status": "failed",
            "error": TIMED_OUT_MESSAGE if timed_out else FAILED_MESSAGE,
            "reason": "timeout" if timed_out else None,
        }
    if not held:
        return {"task_id": task_id, "status": "unknown"}
    stage = "queued" if task["status"] == "pending" else "analyzing"
    return {"task_id": task_id, "status": "running", "stage": stage}
