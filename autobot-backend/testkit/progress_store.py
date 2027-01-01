# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""An in-memory progress store for tests of tracked jobs (#17268): the real tracker over ``fakeredis``."""

from unittest.mock import MagicMock

import fakeredis.aioredis

import task_execution_tracker
from knowledge import acl_epoch, retrieval_invalidation, vectorization_jobs
from testkit.redis_standin import hand_out


def use_fake_progress_store(monkeypatch):
    """Back the tracker and the KB epoch with one fresh store; answers the tracker."""
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    hand_out(monkeypatch, client, task_execution_tracker, acl_epoch, retrieval_invalidation)
    tracker = task_execution_tracker.TaskExecutionTracker(memory_manager=MagicMock())
    monkeypatch.setattr(vectorization_jobs, "get_task_tracker", lambda: tracker)
    return tracker
