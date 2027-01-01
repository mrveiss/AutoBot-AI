# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The two CSV exports: agents as before, and usage with the speech rows beside the language models (#24516)."""

import csv
import io
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from api import analytics_export
from services import speech_usage


def _rows(response) -> list[dict]:
    return list(csv.DictReader(io.StringIO(response.body.decode("utf-8"))))


@pytest.mark.asyncio
async def test_the_agent_export_keeps_its_columns(monkeypatch):
    agent = MagicMock()
    agent.to_csv_row.return_value = ["a1", "chat", 3, 2, 1, 0, 66.7, 33.3, 12, 40, "t"]
    analytics = MagicMock(get_all_agents_metrics=AsyncMock(return_value=[agent]))
    monkeypatch.setattr(analytics_export, "get_agent_analytics", lambda: analytics)
    (row,) = _rows(await analytics_export.export_agent_csv(admin_check=True))
    assert (row["agent_id"], row["total_tokens_used"]) == ("a1", "40")


@pytest.mark.asyncio
async def test_the_usage_export_adds_speech_with_an_unknown_cost(monkeypatch):
    model_call = {"timestamp": "t1", "provider": "p", "model": "m", "input_tokens": 5, "cost_usd": 0.5}
    tracker = MagicMock(get_recent_usage=AsyncMock(return_value=[model_call]))
    monkeypatch.setattr(analytics_export, "get_cost_tracker", lambda: tracker)
    heard = {"timestamp": "t2", "provider": "s", "model": "", "direction": "recognition", "seconds": 2.0}
    stored = json.dumps({**heard, "characters": None, "cost_usd": None, "success": True, "error_kind": None})
    redis = MagicMock(lrange=AsyncMock(return_value=[stored]))
    speech_store = MagicMock(get_redis=AsyncMock(return_value=redis))
    monkeypatch.setattr("services.llm_cost_tracker.get_cost_tracker", lambda: speech_store)
    model_row, speech_row = _rows(await analytics_export.export_usage_csv(limit=10, admin_check=True))
    assert (model_row["cost_usd"], model_row["input_tokens"], model_row["direction"]) == ("0.5", "5", "")
    assert (speech_row["cost_usd"], speech_row["seconds"]) == (speech_usage.UNKNOWN_COST, "2.0")
    assert speech_row["input_tokens"] == ""
    assert redis.lrange.await_args.args == (speech_usage.RECORDS_KEY, 0, 9)
