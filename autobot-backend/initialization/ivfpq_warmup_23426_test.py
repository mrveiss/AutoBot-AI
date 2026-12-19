# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23426: a failed engine build in the startup IVFPQ task is retried a bounded number of times, never tight."""

import asyncio

import pytest

from initialization import ivfpq_warmup


@pytest.fixture
def waits(monkeypatch):
    recorded = []

    async def fake_sleep(seconds):
        recorded.append(seconds)

    monkeypatch.setattr(ivfpq_warmup.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(ivfpq_warmup, "ATTEMPTS", 3)
    monkeypatch.setattr(ivfpq_warmup, "BACKOFF_S", 5)
    return recorded


def test_a_transient_failure_is_retried_with_a_doubling_wait_then_succeeds(monkeypatch, waits):
    outcomes = [RuntimeError("engine down"), RuntimeError("still down"), None]
    calls = []

    async def build_once():
        calls.append(1)
        outcome = outcomes.pop(0)
        if outcome is not None:
            raise outcome

    monkeypatch.setattr(ivfpq_warmup, "_build_once", build_once)
    asyncio.run(ivfpq_warmup._run_ivfpq_build())
    assert len(calls) == 3
    assert waits == [5, 10], "each wait doubles; the loop never spins without sleeping"


def test_the_last_failure_is_raised_after_the_bounded_attempts(monkeypatch, waits):
    calls = []

    async def build_once():
        calls.append(1)
        raise RuntimeError("engine down for good")

    monkeypatch.setattr(ivfpq_warmup, "_build_once", build_once)
    with pytest.raises(RuntimeError):
        asyncio.run(ivfpq_warmup._run_ivfpq_build())
    assert len(calls) == 3 and waits == [5, 10]


def test_a_first_try_success_never_sleeps(monkeypatch, waits):
    async def build_once():
        return None

    monkeypatch.setattr(ivfpq_warmup, "_build_once", build_once)
    asyncio.run(ivfpq_warmup._run_ivfpq_build())
    assert waits == []
