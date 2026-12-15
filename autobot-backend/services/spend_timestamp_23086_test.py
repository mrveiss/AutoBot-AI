# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every spend counter of one LLM call uses the call's own timestamp (#23086).

A call recorded across midnight UTC (or an hour boundary) must land on one day and one hour in the tracker's daily
totals, the tenant's daily total and the hourly counters, however late each writer runs.
"""

from __future__ import annotations

from datetime import datetime, timezone

import fakeredis
import fakeredis.aioredis as fakeredis_async
import pytest
import pytest_asyncio

import services.budget_policy as bp_mod
import services.chat_budget_gate as gate
import services.llm_cost_tracker as tracker_mod
from autobot_shared.time_utils import event_time
from llm_shared.run_credentials import llm_principal_scope
from services.llm_cost_tracker import LLMCostTracker, LLMUsageRecord

USER, ORG, AGENT = "alice", "acme", "agent-1"
EVENT = "2026-12-13T23:59:59.900000+00:00"  # the call, 0.1 s before midnight UTC
LATE = datetime(2026, 12, 14, 0, 0, 5, tzinfo=timezone.utc)  # what a writer that samples the clock afterwards reads


@pytest_asyncio.fixture
async def redis(monkeypatch):
    client = fakeredis_async.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)

    async def _client(*_a, **_k):
        return client

    for module in (bp_mod, gate):
        monkeypatch.setattr(module, "get_async_redis_client", _client)
        monkeypatch.setattr(module, "now_utc", lambda: LATE)
    monkeypatch.setattr(tracker_mod, "now_utc", lambda: LATE)
    monkeypatch.setattr(LLMCostTracker, "get_redis", _client)
    yield client
    await client.aclose()


def _record() -> LLMUsageRecord:
    return LLMUsageRecord(
        provider="p",
        model="m",
        input_tokens=1,
        output_tokens=1,
        cost_usd=2.0,
        timestamp=EVENT,
        session_id=None,
        user_id=USER,
        agent_id=AGENT,
        endpoint=None,
        latency_ms=None,
        success=True,
        error_message=None,
        metadata={},
    )


@pytest.mark.asyncio
async def test_one_call_across_midnight_lands_on_one_day_and_hour_in_every_counter(redis):
    record = _record()
    with llm_principal_scope(USER, ORG):
        await LLMCostTracker()._store_usage_record(record)
        await gate.record_tenant_spend(record)
        await gate.record_hourly_spend(record)

    keys = [k for k in await redis.keys("*") if ":daily:" in k or ":hourly:" in k]
    assert len(keys) >= 6, "tracker daily (total, agent, user), tenant daily and the hourly counters were written"
    assert not [k for k in keys if "2026-12-14" in k], "no counter took the later clock reading"
    assert all(k.endswith(("2026-12-13", "2026-12-13T23")) for k in keys), keys


def test_event_time_prefers_the_records_own_stamp_and_falls_back_for_a_missing_or_unreadable_one():
    assert event_time(EVENT, LATE) == datetime(2026, 12, 13, 23, 59, 59, 900000, tzinfo=timezone.utc)
    assert event_time(None, LATE) == LATE
    assert event_time("not a time", LATE) == LATE


def test_event_time_normalises_an_offset_stamp_to_utc():
    """00:30 at +02:00 is 22:30 UTC the day before: the counters' day and hour are UTC's, not the stamp's."""
    got = event_time("2026-12-14T00:30:00+02:00", LATE)
    assert got == datetime(2026, 12, 13, 22, 30, tzinfo=timezone.utc)
    assert got.utcoffset().total_seconds() == 0 and got.strftime("%Y-%m-%d") == "2026-12-13"
