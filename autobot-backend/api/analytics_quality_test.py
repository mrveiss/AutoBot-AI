# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unit tests for analytics_quality.py source_id scoping (Issue #3436)

Tests the following functionality:
- get_grade helper function
- calculate_health_score helper function
- no_data_response shared helper (api.analytics_shared)
- _resolve_source_root_or_404 guard logic (mocked via sys.modules)
"""

import asyncio
import sys
import threading
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _make_shared_mock(return_path=None):
    """Build a fake api.codebase_analytics.endpoints.shared module."""

    async def fake_resolve(source_id):
        if source_id is None:
            return None
        return return_path

    mod = types.ModuleType("api.codebase_analytics.endpoints.shared")
    mod.resolve_source_root = fake_resolve
    return mod


class TestGetGrade:
    """Tests for get_grade utility function."""

    def test_a_grade_for_high_score(self):
        """Score >= 90 should yield grade A."""
        from api.analytics_quality import QualityGrade, get_grade

        assert get_grade(95.0) == QualityGrade.A

    def test_b_grade_for_mid_score(self):
        """Score >= 80 should yield grade B."""
        from api.analytics_quality import QualityGrade, get_grade

        assert get_grade(85.0) == QualityGrade.B

    def test_c_grade(self):
        """Score >= 70 should yield grade C."""
        from api.analytics_quality import QualityGrade, get_grade

        assert get_grade(75.0) == QualityGrade.C

    def test_d_grade(self):
        """Score >= 60 should yield grade D."""
        from api.analytics_quality import QualityGrade, get_grade

        assert get_grade(65.0) == QualityGrade.D

    def test_f_grade_for_low_score(self):
        """Score < 60 should yield grade F."""
        from api.analytics_quality import QualityGrade, get_grade

        assert get_grade(50.0) == QualityGrade.F

    def test_boundary_score_90(self):
        """Exactly 90 should yield A."""
        from api.analytics_quality import QualityGrade, get_grade

        assert get_grade(90.0) == QualityGrade.A

    def test_boundary_score_just_below_90(self):
        """89.9 should yield B not A."""
        from api.analytics_quality import QualityGrade, get_grade

        assert get_grade(89.9) == QualityGrade.B


class TestCalculateHealthScore:
    """Tests for calculate_health_score helper."""

    def test_returns_health_score_object(self):
        """Should return a HealthScore with overall, grade, and breakdown."""
        from api.analytics_quality import HealthScore, calculate_health_score

        metrics = {
            "maintainability": 80.0,
            "reliability": 75.0,
            "security": 90.0,
            "performance": 70.0,
            "testability": 65.0,
            "documentation": 60.0,
        }
        result = calculate_health_score(metrics)

        assert isinstance(result, HealthScore)
        assert 0 <= result.overall <= 100
        assert result.grade is not None
        assert isinstance(result.breakdown, dict)
        assert isinstance(result.recommendations, list)

    def test_recommendations_for_low_scores(self):
        """Low scores should generate recommendation strings."""
        from api.analytics_quality import calculate_health_score

        metrics = {
            "maintainability": 50.0,
            "reliability": 55.0,
            "security": 45.0,
            "performance": 85.0,
            "testability": 90.0,
            "documentation": 80.0,
        }
        result = calculate_health_score(metrics)

        assert len(result.recommendations) > 0
        rec_text = " ".join(result.recommendations)
        assert any(cat in rec_text.lower() for cat in ["maintainability", "reliability", "security"])

    def test_max_5_recommendations(self):
        """At most 5 recommendations are returned."""
        from api.analytics_quality import calculate_health_score

        metrics = {
            k: 40.0
            for k in ["maintainability", "reliability", "security", "performance", "testability", "documentation"]
        }
        result = calculate_health_score(metrics)
        assert len(result.recommendations) <= 5


class TestNoDataResponse:
    """Tests for the shared no_data_response helper (Issue #12705)."""

    def test_default_message(self):
        """Should return a dict with status=no_data and default message."""
        from api.analytics_shared import no_data_response

        result = no_data_response(
            "No analysis data. Run codebase indexing first.",
            metrics={},
            patterns=[],
            complexity={},
            stats={},
            trends=[],
        )
        assert result["status"] == "no_data"
        assert "message" in result

    def test_custom_message(self):
        """Should return the custom message when provided."""
        from api.analytics_shared import no_data_response

        result = no_data_response("Custom error message", metrics={}, patterns=[], complexity={}, stats={}, trends=[])
        assert result["message"] == "Custom error message"


class TestSourceIdGuardLogic:
    """Tests for _resolve_source_root_or_404 guard (mocked via sys.modules injection)."""

    @pytest.mark.asyncio
    async def test_none_source_id_does_not_raise(self):
        """_resolve_source_root_or_404 with None should return without raising."""
        from api.analytics_quality import _resolve_source_root_or_404

        # Should not raise even without the codebase_analytics package loaded
        await _resolve_source_root_or_404(None)

    @pytest.mark.asyncio
    async def test_unknown_source_id_raises_404(self):
        """_resolve_source_root_or_404 with unknown source_id should raise HTTP 404."""
        from fastapi import HTTPException

        fake_mod = _make_shared_mock(return_path=None)
        with patch.dict(sys.modules, {"api.codebase_analytics.endpoints.shared": fake_mod}):
            from api.analytics_quality import _resolve_source_root_or_404

            with pytest.raises(HTTPException) as exc_info:
                await _resolve_source_root_or_404("nonexistent-id")
            assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_valid_source_id_does_not_raise(self):
        """_resolve_source_root_or_404 with valid source_id should return without raising."""
        fake_mod = _make_shared_mock(return_path=Path("/repos/myproject"))
        with patch.dict(sys.modules, {"api.codebase_analytics.endpoints.shared": fake_mod}):
            from api.analytics_quality import _resolve_source_root_or_404

            # Should not raise
            await _resolve_source_root_or_404("valid-id")


@pytest.fixture(autouse=True)
def _no_real_run_record_store():
    """The problems read looks at the source's run record first; no test opens the real store for it."""
    from api.codebase_analytics import run_status

    with patch.object(run_status, "get_run_collection_async", AsyncMock(return_value=None)):
        yield


class TestProblemScanIsPaged:
    """#23426: the problems scan reads every page of the source's problem rows and keeps its ``where``."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("total", [5, 4, 0])
    async def test_problems_span_pages(self, monkeypatch, total):
        from api import analytics_quality as aq
        from api.codebase_analytics.problem_query import problem_where
        from tests.fixtures.paged_collection import PagedCollection
        from utils import chroma_paging

        monkeypatch.setattr(chroma_paging, "METADATA_PAGE_SIZE", 2)
        metas = [
            {"type": "problem", "source_id": "abc123", "problem_type": f"t{i}", "file_path": ""} for i in range(total)
        ]
        collection = PagedCollection([(f"p{i}", m, "") for i, m in enumerate(metas)])

        with patch("api.codebase_analytics.storage.get_code_collection", return_value=collection):
            problems, _ = await aq._get_problems_from_chromadb(source_root=Path("/tmp/p"), source_id="abc123")

        assert [p["type"] for p in problems] == [f"t{i}" for i in range(total)]
        paged = [c for c in collection.calls if "ids" not in c]
        assert all(c["where"] == problem_where("abc123") for c in paged)
        assert [c["offset"] for c in paged] == [2 * k for k in range(total // 2 + 1)]


class TestPerSourceStatsLookup:
    """Issue #6670: _get_problems_from_chromadb must look up codebase_stats_{source_id} first."""

    def _fake_collection(self, problems_metadatas, stats_by_id):
        """Build a fake ChromaDB collection that records the ids/where it was queried with."""
        calls = []

        def get(**kwargs):
            calls.append(kwargs)
            if "ids" not in kwargs:  # the problems scan: paged contract, limit/offset on every read (#23426)
                assert kwargs.get("limit") is not None and kwargs.get("offset") is not None, "unbounded read"
                lo = kwargs["offset"]
                page = problems_metadatas[lo : lo + kwargs["limit"]]
                return {"ids": [f"p{lo + i}" for i in range(len(page))], "metadatas": page}
            for stats_id in kwargs["ids"]:
                if stats_id in stats_by_id:
                    return {"metadatas": [stats_by_id[stats_id]]}
            return {"metadatas": []}

        collection = MagicMock()
        collection.get = MagicMock(side_effect=get)
        return collection, calls

    @pytest.mark.asyncio
    async def test_uses_per_source_stats_key_when_source_id_provided(self):
        """When source_id is given, the per-source codebase_stats_{id} doc must be tried first."""
        from api import analytics_quality as aq

        collection, calls = self._fake_collection(
            problems_metadatas=[],
            stats_by_id={"codebase_stats_abc123": {"total_files": 42, "total_lines": 1234}},
        )

        with patch("api.codebase_analytics.storage.get_code_collection", return_value=collection):
            problems, stats = await aq._get_problems_from_chromadb(source_root=Path("/tmp/p"), source_id="abc123")

        # Per-source key must be queried; global key must NOT be queried (returned data first)
        id_queries = [c.get("ids") for c in calls if "ids" in c]
        assert ["codebase_stats_abc123"] in id_queries
        assert ["codebase_stats"] not in id_queries
        assert stats["total_files"] == 42

    @pytest.mark.asyncio
    async def test_a_source_without_stats_never_reads_the_global_document(self):
        """If codebase_stats_{id} is absent, the global document is another tree's: no stats (#20513)."""
        from api import analytics_quality as aq

        collection, calls = self._fake_collection(
            problems_metadatas=[],
            stats_by_id={"codebase_stats": {"total_files": 7, "total_lines": 200}},
        )

        with patch("api.codebase_analytics.storage.get_code_collection", return_value=collection):
            problems, stats = await aq._get_problems_from_chromadb(source_root=Path("/tmp/p"), source_id="missing-id")

        id_queries = [c.get("ids") for c in calls if "ids" in c]
        assert ["codebase_stats_missing-id"] in id_queries
        assert ["codebase_stats"] not in id_queries
        assert "total_files" not in stats

    @pytest.mark.asyncio
    async def test_no_global_path_a_missing_source_id_is_refused(self):
        """There is no global stats or problem query: an empty id raises before ChromaDB is touched (#20513)."""
        from api import analytics_quality as aq

        with patch("api.codebase_analytics.storage.get_code_collection") as storage:
            for empty in ("", None):
                with pytest.raises(ValueError):
                    await aq._get_problems_from_chromadb(source_root=Path("/tmp/p"), source_id=empty)
        storage.assert_not_called()


class _ProblemRows:
    """The problem rows of one source; ``reads`` counts the scans, which wait while ``release`` is unset."""

    def __init__(self, metas=(), *, held=False, fail=False):
        self.metas, self.fail, self.reads = list(metas), fail, 0
        self.release = threading.Event()
        if not held:
            self.release.set()

    def get(self, ids=None, limit=None, offset=0, where=None, include=None):
        if ids is not None:
            return {"metadatas": [{"total_files": 3}]}
        self.reads += 1
        assert self.release.wait(10), "the test never released the read"
        if self.fail:
            raise ConnectionError("Server disconnected")
        page = self.metas[offset : offset + limit]
        return {"ids": [f"p{offset + i}" for i in range(len(page))], "metadatas": page}


def _holding(collection):
    return patch("api.codebase_analytics.storage.get_code_collection", return_value=collection)


async def _read_problems(root):
    from api import analytics_quality as aq

    return await aq._get_problems_from_chromadb(source_root=root, source_id="src")


async def _quality_read(collection, root):
    """One read of *collection*. Concurrent readers patch once around all of them (``_holding``)."""
    with _holding(collection):
        return await _read_problems(root)


def _finding(file_path, problem_type="debug_code", line=1):
    return {"problem_type": problem_type, "file_path": file_path, "line_number": line, "severity": "low"}


def _files(root, count):
    for i in range(count):
        (root / f"f{i}.py").write_text("x = 1\n", encoding="utf-8")
    return [_finding(f"f{i}.py") for i in range(count)]


class TestProblemsAreReadOnceAndOffTheLoop:
    """#24663: one root resolve, one shared read, no filtering on the event loop."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("count", [2, 20])
    async def test_the_source_root_is_resolved_once(self, count, tmp_path, monkeypatch):
        collection = _ProblemRows(_files(tmp_path, count))
        resolved, real = [], Path.resolve

        def recording(path, *args, **kwargs):
            resolved.append(path)
            return real(path, *args, **kwargs)

        monkeypatch.setattr(Path, "resolve", recording)
        problems, _ = await _quality_read(collection, tmp_path)

        assert len(problems) == count
        assert resolved.count(tmp_path) == 1

    @pytest.mark.asyncio
    async def test_requests_that_arrive_during_a_read_share_it(self, tmp_path):
        from utils import chroma_shared_read

        async def _both_waiting():
            while sum(audience.waiting for audience in chroma_shared_read._audiences.values()) < 2:
                await asyncio.sleep(0)

        collection = _ProblemRows(_files(tmp_path, 1), held=True)
        with _holding(collection):
            callers = [asyncio.create_task(_read_problems(tmp_path)) for _ in range(2)]
            try:
                await asyncio.wait_for(_both_waiting(), 10)
            finally:
                collection.release.set()
            answers = await asyncio.gather(*callers)

        assert collection.reads == 1
        assert [len(problems) for problems, _ in answers] == [1, 1]

    @pytest.mark.asyncio
    async def test_filtering_does_not_run_on_the_event_loop_thread(self, tmp_path, monkeypatch):
        from api.codebase_analytics import problem_query

        threads, real = [], problem_query.filter_problems_by_file_existence

        def recording(*args):
            threads.append(threading.current_thread())
            return real(*args)

        monkeypatch.setattr(problem_query, "filter_problems_by_file_existence", recording)
        await _quality_read(_ProblemRows(_files(tmp_path, 1)), tmp_path)

        assert threads and threading.current_thread() not in threads

    @pytest.mark.asyncio
    async def test_the_counted_findings_are_the_listed_ones(self, tmp_path):
        """A file the source no longer holds is not counted, and one defect counts once."""
        _files(tmp_path, 1)
        metas = [
            _finding("f0.py", "long_function"),
            _finding("f0.py", "code_smell_long_method"),
            _finding("gone.py"),
            _finding(""),
        ]
        problems, _ = await _quality_read(_ProblemRows(metas), tmp_path)

        assert sorted((p["type"], p["file_path"]) for p in problems) == [("debug_code", ""), ("long_function", "f0.py")]

    @pytest.mark.asyncio
    async def test_a_failed_read_gives_no_data_and_no_score(self, tmp_path):
        from api import analytics_quality as aq

        collection = _ProblemRows(fail=True)
        assert await _quality_read(collection, tmp_path) == ([], {})
        with patch("api.codebase_analytics.storage.get_code_collection", return_value=collection):
            assert await aq.calculate_real_quality_metrics(source_root=tmp_path, source_id="src") is None


# ============================================================================
# Issue #11184: runtime_risk dimension tests
# ============================================================================


class TestQualityWeights:
    """Weights dict must sum to 1.0 after adding runtime_risk (#11184)."""

    def test_weights_sum_to_one(self):
        from api.analytics_quality import _QUALITY_WEIGHTS

        total = sum(_QUALITY_WEIGHTS.values())
        assert abs(total - 1.0) < 1e-9, f"Weights sum to {total}, expected 1.0"

    def test_runtime_risk_key_present(self):
        from api.analytics_quality import _QUALITY_WEIGHTS

        assert "runtime_risk" in _QUALITY_WEIGHTS

    def test_runtime_risk_weight_is_0_10(self):
        from api.analytics_quality import _QUALITY_WEIGHTS

        assert abs(_QUALITY_WEIGHTS["runtime_risk"] - 0.10) < 1e-9

    def test_maintainability_reduced_to_0_20(self):
        from api.analytics_quality import _QUALITY_WEIGHTS

        assert abs(_QUALITY_WEIGHTS["maintainability"] - 0.20) < 1e-9

    def test_testability_reduced_to_0_05(self):
        from api.analytics_quality import _QUALITY_WEIGHTS

        assert abs(_QUALITY_WEIGHTS["testability"] - 0.05) < 1e-9


class TestCalculateRuntimeRiskScore:
    """Unit tests for _calculate_runtime_risk_score (#11184)."""

    def test_empty_map_returns_neutral_100(self):
        """Empty map must return 100.0 — neutral, never drags health down."""
        from api.analytics_quality import _calculate_runtime_risk_score

        assert _calculate_runtime_risk_score({}) == 100.0

    def test_high_risk_yields_low_health(self):
        """High mean runtime_risk → low health score."""
        from api.analytics_quality import _calculate_runtime_risk_score

        # All files near max risk → health near 0
        risk_map = {"a.py": 0.9, "b.py": 0.8, "c.py": 0.95}
        score = _calculate_runtime_risk_score(risk_map)
        assert score < 20.0, f"Expected low health for high risk, got {score}"

    def test_zero_risk_yields_100_health(self):
        """Zero risk across all files → perfect health of 100."""
        from api.analytics_quality import _calculate_runtime_risk_score

        risk_map = {"a.py": 0.0, "b.py": 0.0}
        assert _calculate_runtime_risk_score(risk_map) == 100.0

    def test_health_inversion_formula(self):
        """score == 100 * (1 - mean(risk)) for non-empty map."""
        from api.analytics_quality import _calculate_runtime_risk_score

        risk_map = {"x.py": 0.4, "y.py": 0.6}
        expected = 100.0 * (1.0 - 0.5)  # mean = 0.5
        assert abs(_calculate_runtime_risk_score(risk_map) - expected) < 1e-9

    def test_single_file_uses_that_value(self):
        from api.analytics_quality import _calculate_runtime_risk_score

        risk_map = {"solo.py": 0.3}
        expected = 100.0 * (1.0 - 0.3)
        assert abs(_calculate_runtime_risk_score(risk_map) - expected) < 1e-9


def _touch_files(root, names) -> None:
    for name in names:
        (root / name).write_text("x = 1\n", encoding="utf-8")


class TestDrillDownRuntimeRisk:
    """Tests for the runtime_risk drill-down path (#11184)."""

    @pytest.mark.asyncio
    async def test_returns_top_files_sorted_desc(self, tmp_path):
        """drill-down returns files sorted by runtime_risk descending."""
        risk_map = {"low.py": 0.1, "high.py": 0.9, "mid.py": 0.5}
        _touch_files(tmp_path, risk_map)

        with patch("code_analysis.src.runtime_risk.build_runtime_risk_map", new=AsyncMock(return_value=risk_map)):
            from api import analytics_quality as aq

            result = await aq._drill_down_runtime_risk(tmp_path, limit=10)

        assert result["status"] == "success"
        files = result["files"]
        assert len(files) == 3
        risks = [f["runtime_risk"] for f in files]
        assert risks == sorted(risks, reverse=True)
        assert files[0]["file"] == "high.py"

    @pytest.mark.asyncio
    async def test_empty_map_returns_no_data(self, tmp_path):
        """Empty risk map yields no_data response, not a crash."""
        with patch("code_analysis.src.runtime_risk.build_runtime_risk_map", new=AsyncMock(return_value={})):
            from api import analytics_quality as aq

            result = await aq._drill_down_runtime_risk(tmp_path)

        assert result["status"] == "no_data"

    @pytest.mark.asyncio
    async def test_limit_is_respected(self, tmp_path):
        """Only `limit` top files are returned."""
        risk_map = {f"file{i}.py": i / 100.0 for i in range(20)}
        _touch_files(tmp_path, risk_map)

        with patch("code_analysis.src.runtime_risk.build_runtime_risk_map", new=AsyncMock(return_value=risk_map)):
            from api import analytics_quality as aq

            result = await aq._drill_down_runtime_risk(tmp_path, limit=5)

        assert len(result["files"]) == 5
