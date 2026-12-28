# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22359: the detector publishes each scan under its root; technical debt reads that key, per source."""

import json
from unittest.mock import AsyncMock, patch

import pytest

from api import analytics_debt as debt
from api import analytics_debt_store as store
from code_analysis.src.anti_pattern_cache import ANTI_PATTERN_ROOT_REPORT_TTL, latest_report_key, root_report_key
from code_analysis.src.anti_pattern_detector import AntiPatternDetector


class _AsyncRedis:
    def __init__(self):
        self.data: dict[str, str] = {}

    async def setex(self, key, ttl, value):
        self.data[key] = value


class _SyncRedis:
    def __init__(self, data):
        self.data = data

    def get(self, key):
        return self.data.get(key)


def _god_class_tree(root, name="Big", methods=25):
    body = "".join(f"    def m{i}(self):\n        return {i}\n" for i in range(methods))
    (root / "mod.py").write_text(f"class {name}:\n{body}", encoding="utf-8")


@pytest.mark.asyncio
async def test_a_scan_publishes_the_report_under_its_root_key(tmp_path):
    _god_class_tree(tmp_path)
    redis = _AsyncRedis()
    report = await AntiPatternDetector(redis_client=redis).analyze(root_path=str(tmp_path))
    assert root_report_key(tmp_path) in redis.data
    assert latest_report_key() in redis.data
    assert json.loads(redis.data[root_report_key(tmp_path)])["total_issues"] == report.total_issues


@pytest.mark.asyncio
async def test_debt_for_a_scanned_source_gets_its_anti_patterns(tmp_path):
    _god_class_tree(tmp_path)
    redis = _AsyncRedis()
    await AntiPatternDetector(redis_client=redis).analyze(root_path=str(tmp_path))
    found = await store.get_antipatterns_from_redis(_SyncRedis(redis.data), tmp_path)
    assert found, "a scanned source must yield a non-empty anti_patterns input"


@pytest.mark.asyncio
async def test_no_source_reads_another_sources_anti_patterns(tmp_path):
    scanned, other = tmp_path / "a", tmp_path / "b"
    scanned.mkdir()
    other.mkdir()
    _god_class_tree(scanned)
    redis = _AsyncRedis()
    await AntiPatternDetector(redis_client=redis).analyze(root_path=str(scanned))
    assert await store.get_antipatterns_from_redis(_SyncRedis(redis.data), other) == []


@pytest.mark.asyncio
async def test_calculate_inputs_read_the_key_of_the_sources_scan_root(tmp_path):
    _god_class_tree(tmp_path)
    redis = _AsyncRedis()
    await AntiPatternDetector(redis_client=redis).analyze(root_path=str(tmp_path))
    import api.codebase_analytics as ca

    with (
        patch.object(debt, "resolve_scan_root", new=AsyncMock(return_value=tmp_path)),
        patch.object(ca, "get_code_collection", return_value=None),
        patch.object(ca, "get_redis_connection", new=AsyncMock(return_value=_SyncRedis(redis.data))),
    ):
        inputs = await debt._gather_debt_inputs("src-1")
    assert inputs["anti_patterns"]


def test_the_cache_ttl_reads_its_env_var_and_defaults_to_an_hour(monkeypatch):
    import importlib

    from code_analysis.src import anti_pattern_cache as cache

    try:
        monkeypatch.setenv("AUTOBOT_ANTI_PATTERN_CACHE_TTL", "120")
        assert importlib.reload(cache).ANTI_PATTERN_CACHE_TTL == 120
        monkeypatch.delenv("AUTOBOT_ANTI_PATTERN_CACHE_TTL")
        assert importlib.reload(cache).ANTI_PATTERN_CACHE_TTL == 3600
    finally:
        importlib.reload(cache)


@pytest.mark.asyncio
async def test_a_cached_god_class_record_reaches_debt_as_hard_with_its_tag_and_suggestion(tmp_path):
    _god_class_tree(tmp_path)
    redis = _AsyncRedis()
    await AntiPatternDetector(redis_client=redis).analyze(root_path=str(tmp_path))
    records = await store.get_antipatterns_from_redis(_SyncRedis(redis.data), tmp_path)
    god = next(r for r in records if r["type"] == "god_class")
    item = debt._process_anti_patterns([god])[0]
    assert item.fix_complexity == "hard"
    assert item.tags == ["god_class"]
    assert item.recommendation == json.loads(redis.data[root_report_key(tmp_path)])["anti_patterns"][0]["suggestion"]


class _TtlRedis:
    def __init__(self):
        self.ttls: dict[str, int] = {}

    async def setex(self, key, ttl, value):
        self.ttls[key] = ttl


@pytest.mark.asyncio
async def test_root_report_uses_the_root_ttl_and_latest_key_the_cache_ttl(tmp_path):
    redis = _TtlRedis()
    detector = AntiPatternDetector(redis_client=redis)
    report = await detector.analyze(root_path=str(tmp_path))
    await detector._cache_results(report, str(tmp_path))
    assert redis.ttls[root_report_key(tmp_path)] == ANTI_PATTERN_ROOT_REPORT_TTL
    assert redis.ttls[latest_report_key()] == detector.CACHE_TTL


class _FailingLatestRedis(_TtlRedis):
    async def setex(self, key, ttl, value):
        if key == latest_report_key():
            raise ConnectionError("latest-key write failed")
        await super().setex(key, ttl, value)


@pytest.mark.asyncio
async def test_a_failed_latest_key_write_still_publishes_the_root_report(tmp_path):
    redis = _FailingLatestRedis()
    detector = AntiPatternDetector(redis_client=redis)
    report = await detector.analyze(root_path=str(tmp_path))
    await detector._cache_results(report, str(tmp_path))
    assert root_report_key(tmp_path) in redis.ttls
    assert latest_report_key() not in redis.ttls
