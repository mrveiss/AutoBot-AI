# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A stored result is read from a pool thread with AutoBot's Celery app (#22612).

Celery's current app is per thread: a thread that did not create the app gets an unconfigured one.
"""

from __future__ import annotations

import sys

import fakeredis.aioredis
import pytest

from testkit.redis_standin import hand_out
from utils.celery_task_status import read_latest_task_result, store_latest_task_id


async def test_the_result_is_read_in_a_thread_through_the_apps_backend(monkeypatch):
    celery = pytest.importorskip("celery")
    monkeypatch.delenv("CELERY_RESULT_BACKEND", raising=False)  # it would override the backend below
    app = celery.Celery("thread-read", broker="memory://", backend="cache+memory://", set_as_current=False)
    monkeypatch.setattr(sys.modules["celery_app"], "celery_app", app)
    hand_out(monkeypatch, fakeredis.aioredis.FakeRedis(decode_responses=True))
    app.backend.store_result("t-thread", {"result": {"found": 1}}, "SUCCESS")
    await store_latest_task_id("thread_read:", "t-thread")

    assert (await read_latest_task_result("thread_read:"))["result"] == {"found": 1}
