# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One change of a speech model's files at a time, across all processes: a download or a removal (#24022).

The shape of the embedding switch (``knowledge/embedding_switch.py``): a claim in the work-claim
registry, renewed while the job runs, and a state record in Redis that the page reads. A claim that
lapsed means the process is gone, and the download reads ``stopped``: a person continues it.

Both take the claim, then the files lock; a removal then takes the use lock. None of the three is waited
for, so whoever comes second is refused and nothing can deadlock.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
import uuid
from functools import partial
from typing import Any

from autobot_shared.async_compat import fire_and_forget, retain_task
from autobot_shared.coordination import work_claims
from autobot_shared.env_registry import env
from autobot_shared.leader_lease import worker_identity
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.slug import sanitize_token
from media.audio import model_use
from media.audio.model_download import (
    CHECKSUM,
    DISK_FULL,
    FAILED,
    NOT_WRITABLE,
    DownloadError,
    DownloadStopped,
    download_model,
)
from media.audio.recorded_model import damaged, installed, repaired
from media.audio.speech_models import (
    FILES_LOCK,
    USE_LOCK,
    SpeechModel,
    cache_writable,
    delete_model_files,
    free_bytes,
    model_folder,
    present_bytes,
    try_model_lock,
)

logger = get_logger(__name__)
_removals: set[asyncio.Task] = set()  # those whose request was cancelled

CLAIM_TTL_SECONDS = 60
_BEAT_SECONDS = 2.0
#: With no renewal for this long the download stops, while the claim is still its own.
_GIVE_UP_SHARE = 0.75
_TASK_ID = "speech-model"
_STATE_KEY = "autobot:speech_models:download:{}"

DOWNLOADING = "downloading"
STOPPED = "stopped"
FAILED_STATE = "failed"
INSTALLED = "installed"
ABSENT = "not_installed"


class Refused(ValueError):
    """A request that cannot be done; ``code`` says why."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _scope(model_id: str) -> str:
    return "config:speech-model/" + sanitize_token(model_id, replacement="_", case="lower", max_length=120)


async def _redis() -> Any:
    client = await get_async_redis_client(database="main", decode_responses=True)
    if client is None:
        raise Refused("unavailable")
    return client


async def _claim(model_id: str) -> str:
    """Take the one claim on *model_id*'s files; the owner to release it with."""
    owner = f"{worker_identity()}-{uuid.uuid4().hex[:8]}"
    try:
        result = await work_claims.try_acquire(
            _scope(model_id),
            agent_id=owner,
            task_id=_TASK_ID,
            intent="change a speech model's files",
            ttl_s=CLAIM_TTL_SECONDS,
        )
    except work_claims.ClaimUnavailable as exc:
        raise Refused("unavailable") from exc
    if not isinstance(result, work_claims.WorkClaim):
        raise Refused("busy")
    return owner


async def _release(model_id: str, owner: str) -> None:
    try:
        await work_claims.release_scope(_scope(model_id), agent_id=owner, task_id=_TASK_ID)
    except Exception as exc:  # the claim lapses by its TTL
        logger.warning("speech model %s: could not release its claim: %s", model_id, type(exc).__name__)


async def _held(model_id: str) -> bool:
    try:
        claims = await work_claims.list_claims("config")
    except work_claims.ClaimUnavailable as exc:
        raise Refused("unavailable") from exc
    return any(claim.scope == _scope(model_id) for claim in claims)


async def status(model: SpeechModel) -> dict[str, Any]:
    """``state``, ``done_bytes`` and ``error`` of *model*, as the page shows them."""
    broken = await asyncio.to_thread(damaged, model.model_id)
    if not broken and await asyncio.to_thread(installed, model.model_id):
        return {"state": INSTALLED, "done_bytes": model.size_bytes, "error": ""}
    client = await _redis()
    record = dict(await client.hgetall(_STATE_KEY.format(model.model_id)) or {})
    state = record.get("state", ABSENT)
    if state == DOWNLOADING and not await _held(model.model_id):
        state = STOPPED  # the process that was downloading is gone
    done = int(record.get("done", 0)) if state == DOWNLOADING else await asyncio.to_thread(present_bytes, model)
    if broken and state not in (DOWNLOADING, FAILED_STATE):  # here, but it failed its check: download again
        return {"state": FAILED_STATE, "done_bytes": done, "error": CHECKSUM}
    if state == ABSENT and done:
        state = STOPPED
    elif state == INSTALLED:
        state = ABSENT  # the record outlived the files
    return {"state": state, "done_bytes": done, "error": record.get("error", "") if state == FAILED_STATE else ""}


async def _check_can_download(model: SpeechModel) -> None:
    broken = await asyncio.to_thread(damaged, model.model_id)
    if not broken and await asyncio.to_thread(installed, model.model_id):
        raise Refused(INSTALLED)
    if not await asyncio.to_thread(cache_writable):
        raise Refused(NOT_WRITABLE)
    needed = model.size_bytes - await asyncio.to_thread(present_bytes, model)
    needed += int(env("AUTOBOT_MEDIA_DISK_RESERVE_BYTES"))  # what the download itself keeps free
    if needed > await asyncio.to_thread(free_bytes):
        raise Refused(DISK_FULL)


def _lock_files(model_id: str, name: str) -> int:
    """The exclusive file lock *name*: unlike the claim it cannot lapse under a process that still writes."""
    try:
        model_folder(model_id).mkdir(parents=True, exist_ok=True)
        lock = try_model_lock(model_id, name)
    except OSError as exc:
        raise Refused(NOT_WRITABLE) from exc
    if lock is None:
        raise Refused("in_use" if name == USE_LOCK else "busy")
    return lock


async def _lock_off_loop(model_id: str, name: str) -> int:
    """:func:`_lock_files` in a thread; a caller cancelled while it runs leaves no lock behind."""
    taking = asyncio.ensure_future(asyncio.to_thread(_lock_files, model_id, name))
    try:
        return await asyncio.shield(taking)
    except asyncio.CancelledError:
        taking.add_done_callback(lambda done: done.exception() or os.close(done.result()))
        raise


async def start_download(model: SpeechModel) -> None:
    """Start or continue downloading *model* in the background."""
    await _check_can_download(model)
    client = await _redis()
    owner = await _claim(model.model_id)
    key = _STATE_KEY.format(model.model_id)
    lock, handed_over = None, False
    try:
        lock = await _lock_off_loop(model.model_id, FILES_LOCK)
        done = await asyncio.to_thread(present_bytes, model)
        await client.delete(key)
        await client.hset(key, mapping={"state": DOWNLOADING, "done": done, "error": "", "job": owner})
        fire_and_forget(_run(model, owner, lock), name="speech-model-download")
        handed_over = True
    finally:
        if not handed_over:  # an error, or a request cancelled before the task took both over
            if lock is not None:
                os.close(lock)
            await _release(model.model_id, owner)


async def _check_not_marked(client: Any, model_id: str) -> None:
    try:
        marked = await client.exists(model_use.mark_key(model_id))
    except Exception as exc:  # what cannot be read is not taken as unused
        raise Refused("unavailable") from exc
    if marked:
        raise Refused("in_use")


async def _remove(model: SpeechModel) -> None:
    client = await _redis()
    owner = await _claim(model.model_id)
    locks: list[int] = []
    try:
        for name in (FILES_LOCK, USE_LOCK):
            locks.append(await _lock_off_loop(model.model_id, name))
        await _check_not_marked(client, model.model_id)  # read only once no new use can start
        try:
            await asyncio.to_thread(delete_model_files, model)
        except OSError as exc:
            raise Refused(NOT_WRITABLE) from exc
        await client.delete(_STATE_KEY.format(model.model_id))
    finally:
        for lock in locks:
            os.close(lock)
        await _release(model.model_id, owner)


async def remove_model(model: SpeechModel) -> None:
    """Delete *model*'s files, partial download and state record, unless it is downloading or in use.

    Runs to its end even when the request is cancelled, so the locks outlast the thread that deletes.
    """
    removal = asyncio.create_task(_remove(model), name="speech-model-remove")
    try:
        await asyncio.shield(removal)
    except asyncio.CancelledError:
        retain_task(removal, _removals, label="speech model removal")
        raise


async def request_stop(model_id: str) -> None:
    client = await _redis()
    key = _STATE_KEY.format(model_id)
    running = await client.hget(key, "job")  # read first: the stop names the download seen here, no later one
    if await client.hget(key, "state") != DOWNLOADING or not await _held(model_id):
        raise Refused("not_running")
    await client.hset(key, "stop", running or "")


async def _stop_asked(model: SpeechModel, owner: str) -> bool:
    """The last look before the files are published: a stop may have come since the last beat."""
    try:
        client = await _redis()
        return await client.hget(_STATE_KEY.format(model.model_id), "stop") == owner
    except Exception as exc:
        logger.warning("speech model %s: could not look for a stop: %s", model.model_id, type(exc).__name__)
        return False


class _Progress:
    """What the download reports to, and what the heartbeat tells it back."""

    def __init__(self) -> None:
        self.done = 0
        self.stop = False
        self.lost = False  # the claim could not be renewed: the state record is no longer ours to write

    def __call__(self, done: int) -> bool:
        self.done = done
        return not self.stop


async def _renew(model: SpeechModel, owner: str, progress: _Progress) -> bool:
    """One beat: keep the claim, publish the progress, pick up a stop. False when the claim is gone."""
    scope = _scope(model.model_id)
    if not await work_claims.renew(scope, agent_id=owner, task_id=_TASK_ID, ttl_s=CLAIM_TTL_SECONDS):
        return False
    client = await _redis()
    key = _STATE_KEY.format(model.model_id)
    await client.hset(key, "done", progress.done)
    if await client.hget(key, "stop") == owner:
        progress.stop = True
    return True


async def _beat(model: SpeechModel, owner: str, progress: _Progress, download: asyncio.Task) -> None:
    """Beat until cancelled; end *download* once the claim is lost or could not be renewed for too long."""
    renewed = time.monotonic()
    while True:
        await asyncio.sleep(_BEAT_SECONDS)
        allowed = renewed + CLAIM_TTL_SECONDS * _GIVE_UP_SHARE - time.monotonic()
        try:
            asked = time.monotonic()
            if not await asyncio.wait_for(_renew(model, owner, progress), max(allowed, 0.0)):
                break
            renewed = asked
        except Exception as exc:  # tried again at the next beat, while there is still time
            logger.warning("speech model %s: heartbeat failed: %s", model.model_id, type(exc).__name__)
            if time.monotonic() >= renewed + CLAIM_TTL_SECONDS * _GIVE_UP_SHARE:
                break
    logger.warning("speech model %s: claim not renewed; the download stops", model.model_id)
    progress.lost = progress.stop = True
    download.cancel()  # also while nothing arrives


async def _outcome(model: SpeechModel, progress: _Progress, confirm) -> dict[str, str]:
    try:
        await download_model(model, progress, confirm)
        await asyncio.to_thread(repaired, model.model_id)
        return {"state": INSTALLED, "error": ""}
    except DownloadStopped:
        return {"state": STOPPED, "error": ""}
    except DownloadError as exc:
        logger.warning("speech model %s: download failed: %s", model.model_id, exc.code)
        return {"state": FAILED_STATE, "error": exc.code}
    except Exception:
        logger.exception("speech model %s: download failed", model.model_id)
        return {"state": FAILED_STATE, "error": FAILED}


async def _finish(model: SpeechModel, owner: str, progress: _Progress, outcome: dict[str, str]) -> None:
    if progress.lost:
        return  # another process may own the record now; with no claim it reads as stopped
    client = await _redis()
    await client.hset(_STATE_KEY.format(model.model_id), mapping={**outcome, "done": progress.done})
    await _release(model.model_id, owner)


async def _run(model: SpeechModel, owner: str, lock: int) -> None:
    progress = _Progress()
    download = asyncio.create_task(_outcome(model, progress, partial(_stop_asked, model, owner)))
    heartbeat = asyncio.create_task(_beat(model, owner, progress, download))
    outcome = {"state": STOPPED, "error": ""}  # what stays when the download is cancelled
    try:
        outcome = await download
    except asyncio.CancelledError:
        if not progress.lost:
            raise  # shutdown
    finally:
        heartbeat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await heartbeat
        os.close(lock)
        await _finish(model, owner, progress, outcome)
