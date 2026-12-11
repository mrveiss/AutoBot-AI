# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The spend-recording hook: delivers, warns once per site when unset, never loses the answer (#19650)."""

import asyncio
import logging

import pytest

from autobot_shared import spend_recording as hook
from autobot_shared.async_compat import pending_background_tasks


@pytest.fixture(autouse=True)
def _clean_hook():
    hook._reset_for_tests()
    yield
    hook._reset_for_tests()


@pytest.mark.asyncio
async def test_a_registered_recorder_receives_the_response_site_and_metadata():
    seen = []

    async def recorder(response, *, endpoint, metadata):
        seen.append((response, endpoint, metadata))

    hook.register_spend_recorder(recorder)
    await hook.report_spend("resp", site="site_a", metadata={"k": 1})

    assert seen == [("resp", "site_a", {"k": 1})]


@pytest.mark.asyncio
async def test_no_recorder_warns_once_per_site_and_does_not_raise(caplog):
    with caplog.at_level(logging.WARNING, logger=hook.logger.name):
        await hook.report_spend("r", site="site_a")
        await hook.report_spend("r", site="site_a")
        await hook.report_spend("r", site="site_b")

    warned = [r.getMessage() for r in caplog.records if "no spend recorder" in r.getMessage()]
    assert len(warned) == 2
    assert "site_a" in warned[0] and "site_b" in warned[1]


@pytest.mark.asyncio
async def test_a_failing_recorder_is_logged_and_does_not_raise(caplog):
    async def broken(response, *, endpoint, metadata):
        raise RuntimeError("tracker down")

    hook.register_spend_recorder(broken)
    with caplog.at_level(logging.ERROR, logger=hook.logger.name):
        await hook.report_spend("r", site="site_a")

    failures = [r for r in caplog.records if "Spend recorder failed" in r.getMessage()]
    assert len(failures) == 1 and failures[0].exc_info is not None


@pytest.mark.asyncio
async def test_a_recorder_raising_timeout_itself_is_a_failure_not_lost_spend(caplog):
    async def times_out(response, *, endpoint, metadata):
        raise TimeoutError("upstream timed out")

    hook.register_spend_recorder(times_out)
    with caplog.at_level(logging.ERROR, logger=hook.logger.name):
        await hook.report_spend("r", site="site_t")

    messages = [r.getMessage() for r in caplog.records]
    assert any("Spend recorder failed for site_t" in m for m in messages)
    assert not any("Spend lost" in m for m in messages)


@pytest.mark.asyncio
async def test_registration_toggles_the_registered_flag():
    assert hook.spend_recorder_registered() is False

    async def recorder(response, *, endpoint, metadata):
        return None

    hook.register_spend_recorder(recorder)
    assert hook.spend_recorder_registered() is True


@pytest.mark.asyncio
async def test_a_hung_recorder_cannot_hold_the_caller_past_the_bound(caplog, monkeypatch):
    """#20482: the caller returns after the bound and the overrun is logged."""
    monkeypatch.setattr(hook, "SPEND_RECORD_TIMEOUT_SECONDS", 0.05)
    release = asyncio.Event()

    async def hung(response, *, endpoint, metadata):
        await release.wait()

    hook.register_spend_recorder(hung)
    try:
        with caplog.at_level(logging.WARNING, logger=hook.logger.name):
            await asyncio.wait_for(hook.report_spend("r", site="site_a"), timeout=2)
        assert any("still running" in r.getMessage() for r in caplog.records)
    finally:
        release.set()


@pytest.mark.asyncio
async def test_a_slow_recorder_still_records_after_the_caller_moved_on(monkeypatch):
    """#20482: the bound ends the wait, not the recording."""
    monkeypatch.setattr(hook, "SPEND_RECORD_TIMEOUT_SECONDS", 0.05)
    recorded = []
    release = asyncio.Event()
    done = asyncio.Event()

    async def slow(response, *, endpoint, metadata):
        await release.wait()
        recorded.append(response)
        done.set()

    hook.register_spend_recorder(slow)
    try:
        await hook.report_spend("resp", site="site_a")
        assert recorded == []
    finally:
        release.set()
    await asyncio.wait_for(done.wait(), 2)
    assert recorded == ["resp"]


@pytest.mark.asyncio
async def test_a_never_returning_recorder_is_cancelled_at_the_hard_deadline(caplog, monkeypatch):
    """#20482: the retained task is cancelled, 'spend lost' is logged, and it leaves the background set."""
    monkeypatch.setattr(hook, "SPEND_RECORD_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(hook, "SPEND_RECORD_HARD_FACTOR", 2.0)
    started = asyncio.Event()
    never = asyncio.Event()

    async def hung(response, *, endpoint, metadata):
        started.set()
        await never.wait()

    hook.register_spend_recorder(hung)
    with caplog.at_level(logging.ERROR, logger=hook.logger.name):
        await asyncio.wait_for(hook.report_spend("r", site="site_h"), timeout=2)
        await asyncio.wait_for(started.wait(), 2)
        tasks = [t for t in pending_background_tasks() if t.get_name() == "spend-record-site_h"]
        assert len(tasks) == 1
        await asyncio.wait(tasks, timeout=2)
    assert tasks[0].done() and not tasks[0].cancelled()
    assert any("Spend lost for site_h" in r.getMessage() for r in caplog.records)
    assert not [t for t in pending_background_tasks() if t.get_name() == "spend-record-site_h"]
