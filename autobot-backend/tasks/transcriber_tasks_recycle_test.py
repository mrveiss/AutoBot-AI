# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A worker child with a hung engine exits before its task returns, so it takes no further work (#23121)."""

import asyncio
import contextlib
import os

import pytest

from autobot_shared import worker_loop
from media.audio import pipeline
from tasks import transcriber_tasks
from transcriber import draft


@pytest.mark.parametrize(
    ("hung", "left_behind", "expected"),
    [(True, False, [os.EX_SOFTWARE]), (False, True, [os.EX_SOFTWARE]), (False, False, [])],
)
def test_the_child_exits_at_once_only_when_a_thread_is_stuck(monkeypatch, hung, left_behind, expected):
    exits = []
    monkeypatch.setattr(pipeline, "whisper_engine_hung", lambda: hung)
    monkeypatch.setattr(draft, "separation_left_behind", lambda: left_behind)
    monkeypatch.setattr(transcriber_tasks.os, "_exit", exits.append)
    monkeypatch.setattr(transcriber_tasks.logging, "shutdown", lambda: None)

    transcriber_tasks._recycle_if_a_thread_is_stuck()

    assert exits == expected


def test_a_recording_may_take_longer_than_the_default_wait_of_a_task(monkeypatch):
    async def slow_run(recording_id):
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.Event().wait(), timeout=0.3)
        return {"recording_id": recording_id}

    monkeypatch.setattr(worker_loop, "WORKER_LOOP_RUN_TIMEOUT", 0.05)
    monkeypatch.setattr(transcriber_tasks, "_run_pipeline", slow_run)
    monkeypatch.setattr(pipeline, "whisper_engine_hung", lambda: False)
    try:
        assert transcriber_tasks.transcribe_recording(7) == {"recording_id": 7}
    finally:
        worker_loop.stop_worker_loop()
