# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The startup documentation index run: one worker at a time, and one worker finishes it (#24433, #24613).

Every worker that finds the index incomplete calls :func:`index_until_finished`. The one that holds the
run lease indexes; the others look again after a pause and take the run up when it ended early. The
attempts of one backend start are counted in Redis beside the lease, so its workers share the bound.
A run records each document as it finishes it, so the next attempt embeds only what is missing.
"""

import asyncio
import multiprocessing
import os
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Coroutine, Dict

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


def state_key() -> str:
    """Where this start's run state is kept."""
    return f"knowledge:doc_index:state:{start_id()}"


class _RunState:
    """This start's attempts and outcome. With no answer from Redis a worker goes by what it counted itself."""

    def __init__(self, client_factory: Callable[..., Awaitable[Any]]) -> None:
        self._client_factory = client_factory
        self.key = state_key()

    async def read(self) -> Dict[str, str]:
        """The stored fields; empty when nothing is stored or Redis does not answer."""
        try:
            redis = await self._client_factory(database="main")
            raw = await redis.hgetall(self.key) if redis is not None else {}
        except Exception as exc:  # noqa: BLE001 - the run does not depend on its record
            logger.warning("Doc Index: run state not read: %s", describe_failure(exc))
            return {}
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

    async def end(self, *, complete: bool, stopped: bool = False) -> None:
        """Record how and when an attempt ended; *stopped*: the indexer refused, another try would too."""
        fields = {
            "ended_at": datetime.now(tz=timezone.utc).isoformat(),
            "complete": str(int(complete)),
            "stopped": str(int(stopped)),
        }
        try:
            redis = await self._client_factory(database="main")
            if redis is not None:
                await redis.hset(self.key, mapping=fields)
                await redis.expire(self.key, STATE_TTL_S)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Doc Index: end of the run not recorded: %s", describe_failure(exc))


def _settled(seen: Dict[str, str], counted_here: int) -> bool:
    """Whether nothing is left for this worker to do: finished, refused or out of attempts."""
    attempts = max(counted_here, int(seen.get("attempts", 0)))
    return seen.get("complete") == "1" or seen.get("stopped") == "1" or attempts >= RUN_ATTEMPTS


async def _attempt(indexer: Any, lease: LeaderLease | None, state: _RunState, number: int) -> Any:
    """One ``index_all``, under *lease* when held. The result, or None when it ended early or was refused."""

    async def _run() -> Any:
        result = await indexer.index_all(force=False)
        refused = bool(result.errors) and not result.failed  # returned before any document was tried
        await state.end(complete=not refused, stopped=refused)  # before the lease is released
        return None if refused else result

    try:
        return await (lease.run_while_held(_run) if lease else _run())
    except Exception as exc:  # a lost lease or any other failure: bounded, and the run is incremental
        logger.warning("Doc Index: attempt %d of %d ended early: %s", number, RUN_ATTEMPTS, describe_failure(exc))
        await state.end(complete=False)
        return None


async def index_until_finished(
    indexer: Any,
    client_factory: Callable[..., Awaitable[Any]] = get_async_redis_client,
    lease: LeaderLease | None = None,
) -> Any:
    """Index under the run lease until a run finishes, at most ``RUN_ATTEMPTS`` times for this start.

    Returns the result to the worker that finished the run, None to every other one. With no answer
    from Redis the run goes ahead unleased: a missing index is worse than a double run.
    """
    lease = lease or LeaderLease(DOC_INDEX_RUN_KEY, label="doc index run", client_factory=client_factory)
    state, tried = _RunState(client_factory), 0
    while not _settled(await state.read(), tried):
        held = await lease.hold_or_refresh()
        if held is False:
            logger.debug("Doc Index: another worker is indexing; looking again later")
        elif _settled(await state.read(), tried):  # the holder may have finished since
            await lease.release()
            break
        else:
            tried = await state.count_attempt(tried)
            if tried > RUN_ATTEMPTS:
                await lease.release()
                break
            result = await _attempt(indexer, lease if held else None, state, tried)
            if result is not None or tried >= RUN_ATTEMPTS:
                return result
        await asyncio.sleep(RETRY_PAUSE_S)
    return None


async def run_status(client_factory: Callable[..., Awaitable[Any]] = get_async_redis_client) -> Dict[str, Any] | None:
    """The state of this start's run as the knowledge stats show it; None when there was none."""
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
    ended_at = seen.get("ended_at")
    return {
        "attempts": attempts,
        "running": running,
        "complete": seen.get("complete") == "1",
        "ended_at": ended_at,
        "another_attempt_follows": not running and not _settled(seen, attempts),
    }
