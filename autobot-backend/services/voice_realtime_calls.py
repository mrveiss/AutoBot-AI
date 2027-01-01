# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Realtime voice calls in progress, so that the server can end them.

A call is recorded before its answer is handed out, with the time it has to end by. Every backend worker sweeps
the shared deadlines and ends what is due; a short claim keeps two workers off one call and lapses by itself, so a
call claimed by a worker that died is taken up again. A hang-up that fails is tried again with a growing delay.
A call the time limit ended keeps that reason for a while, so its owner's page can say why it closed (#24418).

This is operational state, kept whatever the telemetry consent: it holds the session id, the provider's name and
call id, the owner's id and the deadline, and nothing about what was said.
"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, replace
from typing import Any, AsyncIterator, Callable

from autobot_shared.env_utils import env_float_clamped, env_int_clamped
from autobot_shared.leader_lease import worker_identity
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.redis_utils import delete_if_value
from autobot_shared.singleton_factory import lazy_singleton
from autobot_shared.ssot_config import config
from autobot_shared.store_authority import system_of_record
from voice_processing.realtime.registry import get_provider_by_id

logger = get_logger(__name__)

SYSTEM_OF_RECORD = system_of_record("voice_realtime_call")

_RECORD_PREFIX = "voice_realtime_call"
_CLAIM_PREFIX = "voice_realtime_call_claim"
#: Sorted set of session ids, scored by the time each call is next to be ended.
_DUE_KEY = "voice_realtime_call_due"

SWEEP_INTERVAL_SECONDS = env_float_clamped(
    "AUTOBOT_VOICE_REALTIME_CALL_SWEEP_SECONDS", 5.0, min_v=1.0, max_v=60.0, positive_finite=True
)
#: How long a claim holds; longer than one hang-up can take.
_CLAIM_SECONDS = 60
_RETRY_FIRST_SECONDS = 5.0
_RETRY_MAX_SECONDS = 300.0
#: How long an entry is kept past its deadline, so a failing hang-up has that long to succeed.
_KEEP_PAST_DEADLINE_SECONDS = 86400
_SWEEP_BATCH = 50
#: The one reason a call entry carries: the code of ``DisconnectReason.DURATION_CAP``.
TIME_LIMIT_REASON = "duration_cap"
#: How long an ended call's entry is kept, for its page to ask how it ended.
_REASON_KEEP_SECONDS = env_int_clamped("AUTOBOT_VOICE_REALTIME_END_REASON_SECONDS", 600, 60, 86400)


class CallNotRecorded(Exception):
    """The call cannot be ended by the server later, so it must not be handed out."""


@dataclass(frozen=True)
class CallInProgress:
    session_id: str
    provider_id: str
    call_id: str
    owner_id: str | None
    deadline: float
    attempts: int = 0
    ended_reason: str | None = None  # set while and after the time limit ends the call


def _record_key(session_id: str) -> str:
    return f"{_RECORD_PREFIX}:{session_id}"


class VoiceRealtimeCalls:
    """The one owner of realtime calls in progress."""

    def __init__(
        self,
        client_factory: Callable[..., Any] | None = None,
        max_seconds: int | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._client_factory = client_factory or get_async_redis_client
        self._max_seconds = config.misc.voice_realtime_max_seconds if max_seconds is None else max_seconds
        self._clock = clock
        self._worker = worker_identity(unique=True)

    async def register(self, session_id: str, provider_id: str, call_id: str | None, owner_id: str | None) -> None:
        """Record a call before it is handed out.

        Raises CallNotRecorded when it cannot be; a call that has an id is hung up first.
        """
        if not call_id:
            raise CallNotRecorded(f"provider {provider_id!r} named no call")
        # A limit of zero or less gives a deadline already reached, as it does for the usage-report check.
        call = CallInProgress(session_id, provider_id, call_id, owner_id, self._clock() + self._max_seconds)
        try:
            await self._store(call)
        except Exception as exc:
            if not await self._hang_up(call):
                logger.error("voice_realtime: an unrecorded call could not be ended session_id=%s", session_id)
            raise CallNotRecorded(f"the call could not be recorded: {exc}") from exc

    async def end_for(self, session_id: str, caller: str | None) -> None:
        """End *caller*'s own call now. Never raises: what fails here is left to the sweep."""
        try:
            redis = await self._redis()
            call = await self._load(redis, session_id)
            if call is None:
                return
            if not caller or call.owner_id != caller:
                logger.warning("voice_realtime: refused to end another user's call session_id=%s", session_id)
                return
            await redis.zadd(_DUE_KEY, {session_id: self._clock()}, xx=True)  # due now, should this attempt fail
            await self._process(redis, session_id)
        except Exception as exc:
            logger.warning("voice_realtime: the call was not ended yet session_id=%s: %s", session_id, exc)

    async def ended_reason(self, session_id: str, caller: str | None) -> str | None:
        """The reason the server ended *caller*'s own call for.

        None, and nothing more, when there is none, the call is another user's or unknown, or Redis cannot be read.
        """
        try:
            call = await self._load(await self._redis(), session_id)
        except Exception as exc:
            logger.warning("voice_realtime: the end reason could not be read session_id=%s: %s", session_id, exc)
            return None
        if call is None or not caller or call.owner_id != caller:
            return None
        return TIME_LIMIT_REASON if call.ended_reason == TIME_LIMIT_REASON else None

    async def sweep(self) -> None:
        """End every call that is due."""
        redis = await self._redis()
        due = await redis.zrangebyscore(_DUE_KEY, "-inf", self._clock(), start=0, num=_SWEEP_BATCH)
        ids = [item.decode() if isinstance(item, bytes) else item for item in due]
        results = await asyncio.gather(*(self._process(redis, sid) for sid in ids), return_exceptions=True)
        for session_id, result in zip(ids, results):
            if isinstance(result, Exception):
                logger.warning("voice_realtime: sweep failed for session_id=%s: %s", session_id, result)

    async def run(self) -> None:
        """Sweep for the life of the process."""
        while True:
            try:
                await self.sweep()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("voice_realtime: call sweep failed: %s", exc)
            await asyncio.sleep(SWEEP_INTERVAL_SECONDS)

    async def _redis(self) -> Any:
        redis = await self._client_factory(database="main")
        if redis is None:
            raise ConnectionError("no Redis client")
        return redis

    async def _store(self, call: CallInProgress) -> None:
        ttl = int(max(self._max_seconds, 0)) + _KEEP_PAST_DEADLINE_SECONDS
        redis = await self._redis()
        async with redis.pipeline(transaction=True) as pipe:
            pipe.set(_record_key(call.session_id), json.dumps(asdict(call)), ex=ttl)
            pipe.zadd(_DUE_KEY, {call.session_id: call.deadline})
            pipe.expire(_DUE_KEY, ttl)
            await pipe.execute()

    async def _load(self, redis: Any, session_id: str) -> CallInProgress | None:
        raw = await redis.get(_record_key(session_id))
        if raw is None:
            return None
        try:
            return CallInProgress(**json.loads(raw))
        except (ValueError, TypeError) as exc:
            logger.error("voice_realtime: unreadable call entry session_id=%s: %s", session_id, exc)
            return None

    @asynccontextmanager
    async def _claim(self, redis: Any, session_id: str) -> AsyncIterator[bool]:
        """Whether this worker alone may process the call now."""
        key = f"{_CLAIM_PREFIX}:{session_id}"
        held = bool(await redis.set(key, self._worker, nx=True, ex=_CLAIM_SECONDS))
        try:
            yield held
        finally:
            if held:
                await delete_if_value(redis, key, self._worker)

    async def _process(self, redis: Any, session_id: str) -> None:
        """Hang up one due call under a claim; drop it once ended, else set the next attempt."""
        async with self._claim(redis, session_id) as held:
            if not held:
                return
            due = await redis.zscore(_DUE_KEY, session_id)  # read again: another worker may have finished it
            if due is None or due > self._clock():
                return
            call = await self._load(redis, session_id)
            if call is None:
                logger.error("voice_realtime: no entry left to end the call by session_id=%s", session_id)
                await redis.zrem(_DUE_KEY, session_id)
                return
            reason = TIME_LIMIT_REASON if self._clock() >= call.deadline else None
            if reason:  # before the hang-up: the page may see the call close before the provider answers here
                await self._mark(redis, replace(call, ended_reason=reason))
            if not await self._hang_up(call):
                await self._retry_later(redis, call)
                return
            await self._forget(redis, call, reason)
            if reason:
                await _record_time_limit_end(session_id)

    async def _mark(self, redis: Any, call: CallInProgress) -> None:
        """Rewrite a call's entry in place. Never raises: the hang-up matters more than its reason."""
        try:
            await redis.set(_record_key(call.session_id), json.dumps(asdict(call)), xx=True, keepttl=True)
        except Exception as exc:
            logger.warning("voice_realtime: the end reason was not kept session_id=%s: %s", call.session_id, exc)

    async def _hang_up(self, call: CallInProgress) -> bool:
        """Whether the provider confirmed the call is over; a failure is logged, never raised."""
        try:
            provider = get_provider_by_id(call.provider_id)
            if provider is None:
                raise LookupError(f"unknown provider {call.provider_id!r}")
            await provider.end_call(call.call_id)
        except Exception as exc:
            logger.warning("voice_realtime: hang-up failed session_id=%s: %s", call.session_id, exc)
            return False
        return True

    async def _retry_later(self, redis: Any, call: CallInProgress) -> None:
        attempts = call.attempts + 1
        delay = min(_RETRY_FIRST_SECONDS * 2 ** min(attempts - 1, 16), _RETRY_MAX_SECONDS)
        # The call is not over, so no reason stays on it.
        entry = json.dumps(asdict(replace(call, attempts=attempts, ended_reason=None)))
        async with redis.pipeline(transaction=True) as pipe:
            pipe.set(_record_key(call.session_id), entry, xx=True, keepttl=True)
            pipe.zadd(_DUE_KEY, {call.session_id: self._clock() + delay}, xx=True)
            await pipe.execute()
        logger.warning(
            "voice_realtime: hang-up attempt %d failed, next in %.0fs session_id=%s", attempts, delay, call.session_id
        )

    async def _forget(self, redis: Any, call: CallInProgress, reason: str | None) -> None:
        """Take an ended call off the deadlines; its entry goes too, unless there is a reason to keep."""
        async with redis.pipeline(transaction=True) as pipe:
            if reason:
                entry = json.dumps(asdict(replace(call, ended_reason=reason)))
                pipe.set(_record_key(call.session_id), entry, ex=_REASON_KEEP_SECONDS)
            else:
                pipe.delete(_record_key(call.session_id))
            pipe.zrem(_DUE_KEY, call.session_id)
            await pipe.execute()


async def _record_time_limit_end(session_id: str) -> None:
    """Note in the usage record that the time limit ended the call, where consent keeps one still open."""
    from services.voice_realtime_telemetry import DisconnectReason, get_voice_realtime_telemetry

    try:
        telemetry = get_voice_realtime_telemetry()
        record = await telemetry.get_session(session_id)
        if record is not None and not record.ended_at:
            await telemetry.session_end(session_id=session_id, reason=DisconnectReason.DURATION_CAP)
    except Exception as exc:
        logger.warning("voice_realtime telemetry end failed session_id=%s: %s", session_id, exc)


get_voice_realtime_calls = lazy_singleton(VoiceRealtimeCalls)
