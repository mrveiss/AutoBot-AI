# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The NPU worker's shared client, pool and queue are handed out only once set up (#24257, #22597)."""

import asyncio

import pytest

from autobot_shared.paths import project_root
from autobot_shared.testkit.module_loader import load_module_from_path

# Loaded by its path: the backend has an ``npu_integration`` of its own. It stands here because pytest does not
# collect the worker's tree.
npu_integration = load_module_from_path(
    "npu_worker_integration_24257",
    project_root() / "autobot-npu-worker" / "core" / "npu_integration.py",
    register=False,
)

GETTERS = [
    (npu_integration.get_npu_client, "NPUWorkerClient", "check_health"),
    (npu_integration.get_npu_pool, "NPUWorkerPool", "start_health_monitor"),
]


@pytest.mark.parametrize("getter,class_name,setup_name", GETTERS)
@pytest.mark.asyncio
async def test_a_failed_setup_leaves_nothing_and_a_second_caller_waits(monkeypatch, getter, class_name, setup_name):
    release = asyncio.Event()
    outcomes = [ConnectionError("down"), None]

    class _Instance:
        ready = False

    async def _setup(instance):
        await release.wait()
        outcome = outcomes.pop(0)
        if outcome:
            raise outcome
        instance.ready = True

    setattr(_Instance, setup_name, _setup)
    monkeypatch.setattr(npu_integration, class_name, _Instance)
    getter.set_for_test(None)
    try:
        release.set()
        with pytest.raises(ConnectionError):
            await getter()
        assert getter.peek() is None

        release.clear()
        first = asyncio.create_task(getter())
        second = asyncio.create_task(getter())
        await asyncio.sleep(0)
        assert not second.done(), "handed out before the setup finished"
        release.set()
        a, b = await asyncio.gather(first, second)
        assert a is b and a.ready
    finally:
        getter.set_for_test(None)
