# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Coverage for the ``category`` default in ``get_category_distribution`` (#14047)."""

import json
from datetime import datetime, timezone

import pytest

from api.analytics_llm_patterns import LLMUsagePatternAnalyzer
from constants.threshold_constants import CategoryDefaults
from testkit.fake_redis_pipeline import FakeAsyncPipeline


def _todays_usage_key() -> str:
    today = datetime.now(tz=timezone.utc).strftime("%Y-%m-%d")
    return f"{LLMUsagePatternAnalyzer()._usage_key}:{today}"


class _FakeRedis:
    def __init__(self, records_by_key):
        self._records_by_key = records_by_key

    async def lrange(self, key, start, end):
        return self._records_by_key.get(key, [])

    def pipeline(self):
        return FakeAsyncPipeline(self)


def _analyzer_with_records(records_by_key):
    analyzer = LLMUsagePatternAnalyzer()

    async def _fake_get_redis():
        return _FakeRedis(records_by_key)

    analyzer._get_redis = _fake_get_redis
    return analyzer


@pytest.mark.asyncio
async def test_missing_category_defaults_to_unknown():
    record = json.dumps({"cost": 1.0})
    analyzer = _analyzer_with_records({_todays_usage_key(): [record]})

    result = await analyzer.get_category_distribution()

    names = [c["category"] for c in result["categories"]]
    assert names == [CategoryDefaults.UNKNOWN]


@pytest.mark.asyncio
async def test_explicit_category_overrides_default():
    record = json.dumps({"cost": 1.0, "category": "coding"})
    analyzer = _analyzer_with_records({_todays_usage_key(): [record]})

    result = await analyzer.get_category_distribution()

    names = [c["category"] for c in result["categories"]]
    assert names == ["coding"]
    assert CategoryDefaults.UNKNOWN not in names


@pytest.mark.asyncio
@pytest.mark.parametrize(("prompt", "tokens"), [("", 0), ("Yes", 1), ("\u6f22" * 40, 10)])
async def test_analyze_prompt_uses_the_shared_token_estimate(monkeypatch, prompt, tokens):
    async def _no_cache(*_args):
        return False

    analyzer = LLMUsagePatternAnalyzer()
    monkeypatch.setattr(analyzer, "_check_cache_potential", _no_cache)
    result = await analyzer.analyze_prompt(prompt)
    assert result["estimated_tokens"] == tokens
