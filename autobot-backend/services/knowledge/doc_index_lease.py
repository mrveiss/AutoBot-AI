# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The startup documentation index run: one worker at a time, and one worker finishes it (#24433, #24613).

Every worker that finds the index incomplete calls :func:`index_until_finished`. The one that holds the
run lease indexes; the others look again after a pause and take the run up when it ended early. The
attempts of one backend start are counted in Redis beside the lease, so its workers share the bound.
A run records each document as it finishes it, so the next attempt embeds only what is missing.

An attempt that is refused, fails, or leaves a document failed is an ended attempt. Only an attempt
with no failure completes the run, and what is written as completed is never taken back.
"""

import asyncio
import multiprocessing
import os
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Coroutine, Dict, Iterator, Tuple

from autobot_shared.env_utils import env_registered
from autobot_shared.leader_lease import LeaderLease
from autobot_shared.logging_manager import get_logger
from autobot_shared.process_group import process_start_id
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.security.failure_description import describe_failure

logger = get_logger(__name__)

DOC_INDEX_RUN_KEY = "knowledge:doc_index:run"
RUN_ATTEMPTS = env_registered("AUTOBOT_DOC_INDEX_RUN_ATTEMPTS")
RETRY_PAUSE_S = env_registered("AUTOBOT_DOC_INDEX_RETRY_PAUSE_S", positive_finite=True)
STATE_TTL_S = env_registered("AUTOBOT_DOC_INDEX_STATE_TTL_S")

_task: asyncio.Task | None = None  # this worker's startup run, for the shutdown to end


class _Holding:
    """One attempt's time under the lease; *over* once the attempt has ended, whoever holds the lease next."""

    def __init__(self, lease: LeaderLease) -> None:
        self.lease, self.over = lease, False


#: The holding of the attempt this context belongs to; copied into its threads.
_HOLDING: ContextVar[_Holding | None] = ContextVar("doc_index_run_holding", default=None)


class LeaseRanOut(BaseException):
    """A write was refused: the run's lease time has passed. Not an ``Exception``, so no document takes it."""


@contextmanager
def writing_under_lease() -> Iterator[None]:
    """Around each write of a thread: refused once the attempt ended, or the lease time has passed since its renewal.

    A worker that stood still wakes in its threads before its loop can cancel the run, and by then another
    worker may have written the same rows. Outside a leased run this does nothing.
    """
    holding = _HOLDING.get()
    if holding is not None and (holding.over or time.monotonic() >= holding.lease.held_until):
        raise LeaseRanOut("the doc index run lease has run out")
    yield


def start_index_run(run: Coroutine[Any, Any, None]) -> None:
    """Run *run* in the background and keep hold of it."""
    global _task
    _task = asyncio.create_task(run, name="doc-index-startup-run")


async def stop_index_run() -> None:
    """Cancel this worker's startup run and wait until it has ended; it releases the lease."""
    if _task is not None and not _task.done():
        _task.cancel()
        await asyncio.gather(_task, return_exceptions=True)


def start_id() -> str:
    """One id for all workers of this backend start: that of the process that spawned them, else our own."""
    parent = multiprocessing.parent_process()
    pid = parent.pid if parent and parent.pid else os.getpid()
    return process_start_id(pid) or str(pid)


def doc_index_state_key() -> str:
    """Where this start's run state is kept."""
    return f"knowledge:doc_index:state:{start_id()}"


class _RunState:
    """This start's attempts and outcome. With no answer from Redis a worker goes by what it counted itself.

    ``answered`` says whether Redis has ever answered this worker."""

    def __init__(self, client_factory: Callable[..., Awaitable[Any]]) -> None:
        self._client_factory = client_factory
        self.key = doc_index_state_key()
        self.answered = False

    async def read(self) -> Dict[str, str]:
        """The stored fields; empty when nothing is stored or Redis does not answer."""
        try:
            redis = await self._client_factory(database="main")
            if redis is None:
                return {}
            raw = await redis.hgetall(self.key)
        except Exception as exc:  # noqa: BLE001 - the run does not depend on its record
            logger.warning("Doc Index: run state not read: %s", describe_failure(exc))
            return {}
        self.answered = True
        return {decode_redis_value(k): decode_redis_value(v) for k, v in raw.items()}

    async def count_attempt(self, counted_here: int) -> int:
        """Count one more attempt; returns its number."""
        try:
            redis = await self._client_factory(database="main")
            if redis is not None:
                stored = int(await redis.hincrby(self.key, "attempts", 1))
                await redis.expire(self.key, STATE_TTL_S)
                return max(stored, counted_here + 1)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Doc Index: attempt not counted in Redis: %s", describe_failure(exc))
        return counted_here + 1

    async def end(self, *, complete: bool) -> None:
        """Record when an attempt ended. A completed run has a field of its own, which no later end touches."""
        field = "completed_at" if complete else "ended_at"
        try:
            redis = await self._client_factory(database="main")
            if redis is not None:
                await redis.hset(self.key, field, datetime.now(tz=timezone.utc).isoformat())
                await redis.expire(self.key, STATE_TTL_S)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Doc Index: end of the run not recorded: %s", describe_failure(exc))


def index_run_completed(result: Any) -> bool:
    """Whether every document was reached and stored: a refusal has errors, a failed document a count."""
    return not result.errors and not result.failed


def log_run_end(result: Any) -> None:
    """The closing line of the startup run."""
    log, outcome = (logger.info, "done") if index_run_completed(result) else (logger.warning, "incomplete")
    log(
        "Doc Index: %s — %d indexed, %d failed, %d skipped in %.1fs",
        outcome,
        result.success,
        result.failed,
        result.skipped,
        result.elapsed_seconds,
    )


def _settled(seen: Dict[str, str], counted_here: int) -> bool:
    """Whether nothing is left for this worker to do: completed, or out of attempts."""
    return "completed_at" in seen or max(counted_here, int(seen.get("attempts", 0))) >= RUN_ATTEMPTS


def _close(holding: _Holding | None) -> None:
    """End the holding: a thread the attempt left behind writes nothing more."""
    if holding:
        holding.over = True


async def _attempt(indexer: Any, lease: LeaderLease | None, state: _RunState, number: int) -> Tuple[bool, Any]:
    """One ``index_all``, under *lease* when held: (completed, its result, or None when it did not return)."""

    holding = _Holding(lease) if lease else None

    async def _run() -> Tuple[bool, Any]:
        _HOLDING.set(holding)
        try:
            result = await indexer.index_all(force=False)
        finally:
            _close(holding)  # before the lease is released: another worker may take the key at once
        complete = index_run_completed(result)
        await state.end(complete=complete)  # before the lease is released
        return complete, result

    try:
        return await (lease.run_while_held(_run) if lease else _run())
    except (Exception, LeaseRanOut) as exc:  # a lost lease or any other failure: bounded, and incremental
        logger.warning("Doc Index: attempt %d of %d ended early: %s", number, RUN_ATTEMPTS, describe_failure(exc))
        await state.end(complete=False)
        return False, None
    finally:
        _close(holding)  # also when the run never started


async def _ask(lease: LeaderLease) -> bool | None:
    """``hold_or_refresh``, with a client that cannot be had counted as no answer."""
    try:
        return await lease.hold_or_refresh()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Doc Index: run lease not asked for: %s", describe_failure(exc))
        return None


async def index_until_finished(
    indexer: Any,
    client_factory: Callable[..., Awaitable[Any]] = get_async_redis_client,
    lease: LeaderLease | None = None,
    after_attempt: Callable[[Any], Awaitable[None]] | None = None,
) -> Any:
    """Index under the run lease until a run completes, at most ``RUN_ATTEMPTS`` times for this start.

    *after_attempt* gets each result; the last one goes to the worker that made it, None to the others. A worker
    Redis never answered runs unleased (no index is worse than a double run); one it has answered waits."""
    lease = lease or LeaderLease(DOC_INDEX_RUN_KEY, label="doc index run", client_factory=client_factory)
    state, tried, answered = _RunState(client_factory), 0, False
    while not _settled(await state.read(), tried):
        held = await _ask(lease)
        answered = answered or state.answered or held is not None
        if held is False or (held is None and answered):
            logger.debug("Doc Index: another worker is indexing, or Redis is silent; looking again later")
        elif _settled(await state.read(), tried) or (tried := await state.count_attempt(tried)) > RUN_ATTEMPTS:
            await lease.release()  # the holder may have finished since, or used the last attempt
            break
        else:
            complete, result = await _attempt(indexer, lease if held else None, state, tried)
            if after_attempt and result is not None:
                await after_attempt(result)
            if complete or tried >= RUN_ATTEMPTS:
                return result
        await asyncio.sleep(RETRY_PAUSE_S)
    return None


async def doc_index_run_status(
    client_factory: Callable[..., Awaitable[Any]] = get_async_redis_client,
) -> Dict[str, Any] | None:
    """The state of this start's run as the knowledge statistics show it; None when there was none."""
    seen = await _RunState(client_factory).read()
    if not seen:
        return None
    try:
        redis = await client_factory(database="main")
        running = bool(redis is not None and await redis.exists(DOC_INDEX_RUN_KEY))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Doc Index: run lease not read: %s", describe_failure(exc))
        running = False
    attempts = int(seen.get("attempts", 0))
    return {
        "attempts": attempts,
        "running": running,
        "complete": "completed_at" in seen,
        "ended_at": seen.get("completed_at") or seen.get("ended_at"),
        "another_attempt_follows": not running and not _settled(seen, attempts),
    }
