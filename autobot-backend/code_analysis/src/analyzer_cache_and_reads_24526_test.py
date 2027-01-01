# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24526: the code analyzers share one Redis cache and one off-loop read of source files."""

import asyncio
import fnmatch
import importlib
import pathlib
import sys
from unittest.mock import MagicMock

import pytest

from code_analysis.src import result_cache, source_reader

# The architecture analyzer imports its package by bare name, as its scripts run it.
sys.path.append(str(pathlib.Path(__file__).resolve().parent))

#: module -> (class, the keys it owns)
OWNERS = {
    "api_consistency_analyzer": ("APIConsistencyAnalyzer", "api_analysis:*"),
    "architectural_pattern_analyzer": ("ArchitecturalPatternAnalyzer", "architecture_analysis:*"),
    "code_analyzer": ("CodeAnalyzer", "code_analysis:*"),
    "env_analyzer": ("EnvironmentAnalyzer", "env_analysis:*"),
    "ownership_analyzer": ("OwnershipAnalyzer", "ownership_analysis:*"),
    "performance_analyzer": ("LegacyPerformanceAnalyzer", "perf_analysis:*"),
    "security_analyzer": ("LegacySecurityAnalyzer", "security_analysis:*"),
    "testing_coverage_analyzer": ("TestingCoverageAnalyzer", "testing_analysis:*"),
}
#: these write a report and clear nothing
WRITERS = {
    "code_quality_dashboard": "CodeQualityDashboard",
    "frontend_analyzer": "FrontendAnalyzer",
    "patch_generator": "AutomatedFixGenerator",
}
#: module, class, the method that walks the tree, the method each file's text goes to
READERS = [
    ("api_consistency_analyzer", "APIConsistencyAnalyzer", "_discover_api_endpoints", "_extract_endpoints_from_file"),
    ("code_analyzer", "CodeAnalyzer", "_extract_all_functions", "_extract_functions_from_file"),
    ("env_analyzer", "EnvironmentAnalyzer", "_scan_for_hardcoded_values", "_scan_file_for_hardcoded_values"),
    ("frontend_analyzer", "FrontendAnalyzer", "_discover_frontend_components", "_analyze_file_component"),
    ("frontend_analyzer", "FrontendAnalyzer", "_analyze_frontend_issues", "_analyze_file_issues"),
    ("testing_coverage_analyzer", "TestingCoverageAnalyzer", "_discover_all_functions", "_extract_functions_from_file"),
    (
        "testing_coverage_analyzer",
        "TestingCoverageAnalyzer",
        "_discover_test_functions",
        "_extract_test_functions_from_file",
    ),
    (
        "architectural_analysis.component_discovery",
        "ComponentDiscovery",
        "discover_components",
        "_extract_components_from_file",
    ),
]


def _class(module: str, name: str):
    return getattr(importlib.import_module(f"code_analysis.src.{module}"), name)


class _PagedRedis:
    """Async stand-in that hands SCAN results out two keys at a time."""

    def __init__(self, keys=()):
        self.data = {key: "old" for key in keys}
        self.ttls: dict = {}
        self.pages = 0

    async def scan_iter(self, match=None, count=10):
        keys = list(self.data)
        for start in range(0, len(keys), 2):
            self.pages += 1
            for key in keys[start : start + 2]:
                if fnmatch.fnmatchcase(key, match):
                    yield key

    async def delete(self, *keys):
        return sum(1 for key in keys if self.data.pop(key, None) is not None)

    async def setex(self, key, ttl, value):
        self.data[key], self.ttls[key] = value, ttl


class _DownRedis:
    async def scan_iter(self, match=None, count=10):
        raise ConnectionError("down")
        yield  # pragma: no cover  -- makes this an async generator

    async def setex(self, key, ttl, value):
        raise ConnectionError("down")


@pytest.fixture
def tree(tmp_path_factory):
    """One readable and one undecodable file, under a path no analyzer skips."""
    root = tmp_path_factory.mktemp("tree")
    for stem in ("good", "good_test"):
        (root / f"{stem}.py").write_text('@app.get("/users")\ndef list_users():\n    return []\n', encoding="utf-8")
    for stem in ("bad", "bad_test"):
        (root / f"{stem}.py").write_bytes(b"\xff\xfe not utf-8")
    return root


@pytest.mark.parametrize("module", sorted(OWNERS))
@pytest.mark.asyncio
async def test_clearing_removes_only_the_analyzers_own_keys(module):
    name, pattern = OWNERS[module]
    prefix = pattern.rstrip("*")
    own = [f"{prefix}{i}" for i in range(5)]
    others = [f"{other.rstrip('*')}keep" for _, other in OWNERS.values() if other != pattern]
    redis = _PagedRedis([*others[:3], *own, *others[3:]])

    await _class(module, name)(redis_client=redis)._clear_cache()

    assert sorted(redis.data) == sorted(others)
    assert redis.pages > 1


@pytest.mark.parametrize("module", sorted({*OWNERS, *WRITERS}))
def test_each_analyzer_uses_the_shared_cache(module):
    name = OWNERS[module][0] if module in OWNERS else WRITERS[module]
    cls = _class(module, name)
    assert issubclass(cls, result_cache.AnalysisResultCacheMixin)
    assert not {"_cache_results", "_clear_cache", "_ensure_redis"} & set(vars(cls))
    assert cls.CACHE_PATTERN == OWNERS.get(module, (None, None))[1]


@pytest.mark.asyncio
async def test_a_redis_fault_leaves_the_analysis_result_and_warns_once(tree, monkeypatch):
    logger = MagicMock()
    monkeypatch.setattr(result_cache, "logger", logger)
    analyzer = _class("api_consistency_analyzer", "APIConsistencyAnalyzer")(redis_client=_DownRedis())

    results = await analyzer.analyze_api_consistency(str(tree), ["good.py"])

    assert results["total_endpoints"] >= 1
    assert logger.warning.call_count == 1
    assert logger.debug.call_count == 1


@pytest.mark.parametrize("module,name,walk,take", READERS, ids=[f"{r[0]}-{r[2]}" for r in READERS])
@pytest.mark.asyncio
async def test_one_unreadable_file_does_not_stop_the_others(module, name, walk, take, tree, monkeypatch):
    analyzer = _class(module, name)()
    received = {}

    async def record(file_path, content):
        received[pathlib.Path(file_path).name] = content
        return None if take == "_analyze_file_component" else []

    monkeypatch.setattr(analyzer, take, record)
    await getattr(analyzer, walk)(str(tree), ["*.py"])

    assert received
    assert all(file.startswith("good") and "list_users" in text for file, text in received.items())


@pytest.mark.asyncio
async def test_the_pattern_detector_reads_through_the_shared_reader(tree, monkeypatch):
    detector = _class("architectural_analysis.pattern_detector", "PatternDetector")()
    received = []
    monkeypatch.setattr(detector, "_find_patterns_in_content", lambda path, *_: received.append(path.name))

    await detector.detect_patterns(str(tree), ["*.py"])

    assert sorted(received) == ["good.py", "good_test.py"]


@pytest.mark.asyncio
async def test_the_fix_generator_reads_each_named_file_once(tree):
    generator = _class("patch_generator", "AutomatedFixGenerator")
    good, bad = str(tree / "good.py"), str(tree / "bad.py")

    sources = await generator._named_sources([{"file": good}, {"file": good}, {"file": bad}, {}])

    assert list(sources) == [good]
    assert sources[good][1] == "def list_users():"


@pytest.mark.asyncio
async def test_files_are_read_in_one_thread_call_per_batch(tree, monkeypatch):
    calls = []
    real = asyncio.to_thread

    async def counting(func, *args):
        calls.append(len(args[0]))
        return await real(func, *args)

    monkeypatch.setattr(source_reader, "READ_BATCH", 2)
    monkeypatch.setattr(source_reader.asyncio, "to_thread", counting)
    paths = [tree / "good.py"] * 5

    assert len([p async for p, _ in source_reader.iter_sources(paths)]) == 5
    assert calls == [2, 2, 1]
