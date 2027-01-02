# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The stage of a transcription run and, where it is known, the share of the recording done (#18746).

The run is in a Celery worker and the progress stream in the backend, so each run keeps one short-lived Redis
entry under its own run id: a superseded run writes only its own entry, and the next run never reads it.

A percentage is the position in the recording that finished speaker turns or finished pieces have reached.
Work whose end cannot be foreseen has none, and none is ever estimated.

Writing never holds a run up: a report only notes the latest state, and one writer task sends it.
"""

import asyncio
import contextlib
import json
from contextvars import ContextVar
from typing import Iterator

from autobot_shared.env_registry import env
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.store_authority import system_of_record
from media.audio.chunked_transcription import watching_pieces

logger = get_logger(__name__)

SYSTEM_OF_RECORD = system_of_record("transcriber_run_progress")

STAGE_READING = "reading"
STAGE_SEPARATING = "separating"
STAGE_TRANSCRIBING = "transcribing"
STAGE_SAVING = "saving"
_STAGES = frozenset({STAGE_READING, STAGE_SEPARATING, STAGE_TRANSCRIBING, STAGE_SAVING})


def _key(recording_id: int, run_id: int) -> str:
    return f"autobot:transcriber:progress:{recording_id}:{run_id}"


async def _redis():
    client = await get_async_redis_client(database="main")
    if client is None:
        raise ConnectionError("Redis is not available")
    return client


class RunProgress:
    """The progress of one run. Used on the event loop, except :meth:`done_from_thread`."""

    def __init__(self, recording_id: int, run_id: int) -> None:
        self._key = _key(recording_id, run_id)
        self._loop = asyncio.get_running_loop()
        self._stage = STAGE_READING
        self._percent: int | None = None
        self._highest = 0
        self._duration = 0.0
        self._dirty = False
        self._closed = False
        self._logged = False
        self._writer: asyncio.Task | None = None

    def set_duration(self, seconds: float) -> None:
        self._duration = seconds

    def stage(self, name: str) -> None:
        self._stage, self._percent = name, None
        self._changed()

    def done(self, seconds: float | None) -> None:
        """The recording is done up to *seconds*; None withdraws the number of a pass that failed.

        100 belongs to a saved result, and a pass that starts over shows no number until it is past the last one.
        """
        percent = None
        if seconds is not None and self._duration > 0:
            share = int(100 * seconds / self._duration)
            if share >= 100:
                return
            if share >= self._highest:
                percent = self._highest = share
        if percent != self._percent:
            self._percent = percent
            self._changed()

    def done_from_thread(self, seconds: float | None) -> None:
        if not self._closed:
            with contextlib.suppress(RuntimeError):  # the loop has gone: a thread left behind by its run
                self._loop.call_soon_threadsafe(self.done, seconds)

    def close(self) -> None:
        self._closed = True
        if self._writer is not None:
            self._writer.cancel()

    def _changed(self) -> None:
        if self._closed:
            return
        self._dirty = True
        if self._writer is None or self._writer.done():
            self._writer = self._loop.create_task(self._write_latest())

    async def _write_latest(self) -> None:
        """Write the newest state, at most once per write interval."""
        while self._dirty:
            self._dirty = False
            await self._write()
            await asyncio.sleep(env("AUTOBOT_TRANSCRIBER_PROGRESS_WRITE_SECONDS"))

    async def _write(self) -> None:
        entry = {"stage": self._stage}
        if self._percent is not None:
            entry["percent"] = self._percent
        try:
            client = await _redis()
            await client.set(self._key, json.dumps(entry), ex=env("AUTOBOT_TRANSCRIBER_PROGRESS_TTL_SECONDS"))
        except Exception as exc:
            if not self._logged:
                self._logged = True
                logger.warning("Progress of a run is not written (%s): %s", self._key, type(exc).__name__)


_current: ContextVar[RunProgress | None] = ContextVar("transcriber_run_progress", default=None)


@contextlib.contextmanager
def tracking_run(recording_id: int, run_id: int) -> Iterator[None]:
    """Reports made inside this block are those of run *run_id*."""
    progress = RunProgress(recording_id, run_id)
    progress.stage(STAGE_READING)
    token = _current.set(progress)
    try:
        yield
    finally:
        _current.reset(token)
        progress.close()


def report_stage(name: str) -> None:
    if progress := _current.get():
        progress.stage(name)


def report_duration(seconds: float) -> None:
    if progress := _current.get():
        progress.set_duration(seconds)


@contextlib.contextmanager
def transcribing_whole_file() -> Iterator[None]:
    """One call for the whole file: a number only if the engine takes it in pieces."""
    progress = _current.get()
    if progress is None:
        yield
        return
    progress.stage(STAGE_TRANSCRIBING)
    with watching_pieces(progress.done_from_thread):
        yield


def reporting_turns(turns: list) -> Iterator:
    """*turns*, sorted by start, reporting after each how far the recording is done.

    Never past the start of the next turn: a long turn can end after one that is still to be heard.
    """
    report_stage(STAGE_TRANSCRIBING)
    reached = 0.0
    for index, turn in enumerate(turns):
        yield turn
        reached = max(reached, turn.end_time)
        progress = _current.get()
        if progress and index + 1 < len(turns):
            progress.done(min(reached, turns[index + 1].start_time))


async def read_progress(recording_id: int, run_id: int, timeout: float) -> dict:
    """``{"stage": ..., "percent": ...}`` of that run, either key left out when unknown. Never raises."""

    async def fetch():
        return await (await _redis()).get(_key(recording_id, run_id))

    try:
        raw = await asyncio.wait_for(fetch(), timeout)
        entry = json.loads(raw) if raw else {}
        if entry.get("stage") not in _STAGES:
            return {}
        percent = entry.get("percent")
        known = {"percent": percent} if isinstance(percent, int) and 0 <= percent < 100 else {}
        return {"stage": entry["stage"], **known}
    except Exception as exc:
        logger.debug("Progress of recording %d could not be read: %s", recording_id, type(exc).__name__)
        return {}
