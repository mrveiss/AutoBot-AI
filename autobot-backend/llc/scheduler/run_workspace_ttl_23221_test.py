# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A run's workspace lease outlives the run-stall timeout, so the stall sweep always releases it first (#23221)."""

import uuid
from unittest.mock import AsyncMock

import pytest

from llc.scheduler import run_workspace
from llc.services.run_liveness import DEFAULT_STALL_TIMEOUT_SECONDS, stall_timeout_seconds


def test_the_run_lease_is_longer_than_the_stall_timeout_by_the_margin():
    assert run_workspace.run_lease_ttl_seconds() > stall_timeout_seconds()
    assert run_workspace.run_lease_ttl_seconds() == (
        stall_timeout_seconds() + run_workspace.STALLED_SWEEP_INTERVAL_SECONDS + run_workspace.RUN_LEASE_MARGIN_SECONDS
    )


def test_the_run_lease_covers_one_full_sweep_interval_past_the_stall_timeout():
    """The sweep runs hourly, so a run stalled just after a sweep is only closed out up to an interval later."""
    assert run_workspace.STALLED_SWEEP_INTERVAL_SECONDS >= 60 * 60
    assert (
        run_workspace.run_lease_ttl_seconds() >= stall_timeout_seconds() + run_workspace.STALLED_SWEEP_INTERVAL_SECONDS
    )


def test_the_margin_is_never_zero():
    assert run_workspace.RUN_LEASE_MARGIN_SECONDS >= 60


def test_a_raised_stall_timeout_raises_the_run_lease_with_it(monkeypatch):
    monkeypatch.setenv("LLC_RUN_STALL_TIMEOUT_SECONDS", str(DEFAULT_STALL_TIMEOUT_SECONDS * 3))

    assert stall_timeout_seconds() == DEFAULT_STALL_TIMEOUT_SECONDS * 3
    assert run_workspace.run_lease_ttl_seconds() > DEFAULT_STALL_TIMEOUT_SECONDS * 3


@pytest.mark.asyncio
async def test_a_run_is_granted_its_lease_for_the_run_ttl_not_the_default_one(monkeypatch):
    acquire = AsyncMock()
    monkeypatch.setattr(run_workspace, "acquire_lease", acquire)
    agent = {"company_id": uuid.uuid4(), "adapter_config": {"workspace_dir": "/w/run"}}

    assert await run_workspace.acquire_run_workspace(object(), agent, "agent-1", uuid.uuid4(), None) is True

    ttl = acquire.await_args.kwargs["ttl_seconds"]
    assert ttl == run_workspace.run_lease_ttl_seconds() and ttl > stall_timeout_seconds()
