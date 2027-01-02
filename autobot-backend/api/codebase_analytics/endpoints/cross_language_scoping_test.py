# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Regression tests for cross-project cross-language-pattern leakage (Issue #12356).

The ``/cross-language/*`` analytics endpoints accepted a ``source_id`` but
ignored it: the detector defaulted to AutoBot's own root and a single global
``_analysis_cache["latest"]`` entry, so opening one project's cross-language
analysis could return another project's patterns. The
``CrossLanguagePatternDetector`` also stored/queried its ChromaDB pattern
collection with no source scoping, so two projects sharing a fallback ChromaDB
path could cross-match.

These tests assert the fix end-to-end:
- the read routes serve only the requested source's stored analysis;
- one source can never read another source's cached analysis;
- the detector tags every stored pattern with ``source_id``, filters queries by
  it, and keys its embedding cache per source.
"""

import importlib.util
import json
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest


# ---------------------------------------------------------------------------
# Endpoint-level isolation
# ---------------------------------------------------------------------------
def _stored(owner):
    """A stored analysis (``to_dict`` shape) that names its owner."""
    return {"dto_mismatches": [{"owner": owner}]}


@pytest.fixture
def stored(monkeypatch):
    """Per-source stored analyses behind the read routes; no run is going and none ended badly."""
    from utils import cross_language_runs as runs

    analyses: dict = {}

    async def _latest(source_id, *, strict=False):
        return analyses.get(source_id)

    monkeypatch.setattr(runs, "latest_analysis", _latest)
    monkeypatch.setattr(runs, "analysis_holder", AsyncMock(return_value=None))
    monkeypatch.setattr(runs, "last_run_problem", AsyncMock(return_value=None))
    return analyses


class TestCrossLanguageCacheScoping:
    """The stored analysis must be keyed per source, not global."""

    def test_the_run_claim_is_per_source(self):
        from utils import cross_language_runs as runs

        with pytest.raises(ValueError):
            runs._scope(None)
        assert runs._scope("A") != runs._scope("B")

    async def test_one_source_never_reads_anothers_analysis(self, stored):
        """Project A's stored patterns are invisible to a project-B request."""
        from api.codebase_analytics.endpoints import cross_language_patterns as clp

        stored["A"] = _stored("A")

        resp_b = await clp.get_dto_mismatches(source_id="B")
        assert resp_b.status_code == 400
        assert b"owner" not in resp_b.body

        data_a = json.loads((await clp.get_dto_mismatches(source_id="A")).body)
        assert data_a["status"] == "success"
        assert data_a["total"] == 1
        assert data_a["mismatches"] == [{"owner": "A"}]

    async def test_summary_scoped_to_source(self, stored):
        """/summary returns 'empty' for an unseeded source rather than another's summary."""
        from api.codebase_analytics.endpoints import cross_language_patterns as clp

        stored["A"] = _stored("A")

        data_b = json.loads((await clp.get_cross_language_summary(source_id="B")).body)
        assert data_b["status"] == "empty"
        assert data_b["has_cached_data"] is False

    async def test_clear_cache_scoped_to_source(self, monkeypatch):
        """Clearing one source's cache names that source only."""
        from api.codebase_analytics.endpoints import cross_language_patterns as clp
        from utils import cross_language_runs as runs

        cleared = AsyncMock()
        monkeypatch.setattr(runs, "clear_latest", cleared)

        await clp.clear_cross_language_cache(source_id="A")

        cleared.assert_awaited_once_with("A")


# ---------------------------------------------------------------------------
# A failed semantic step is listed in ``analysis.incomplete`` and fails nothing else
# ---------------------------------------------------------------------------
_CAUSE = "boom /srv/private/tree"


def _collection(broken=""):
    """A ChromaDB collection whose ``add`` or ``query`` fails when *broken* names it."""

    def _call(name, answer=None):
        return AsyncMock(return_value=answer, side_effect=RuntimeError(_CAUSE) if broken == name else None)

    return types.SimpleNamespace(add=_call("add"), query=_call("query", {"distances": [[]], "ids": [[]]}))


async def _incomplete_after(monkeypatch, step) -> list:
    """``analysis.incomplete`` of a run whose whole detection is *step(detector)*."""
    detector = _load_real_detector_class()(use_cache=False, source_id="errors")

    async def _detect(analysis):
        await step(detector)
        return [], []

    monkeypatch.setattr(detector, "_run_pattern_detection", _detect)
    monkeypatch.setattr(detector, "_get_embedding_cache", AsyncMock(return_value=None))
    analysis = await detector.run_analysis()
    assert analysis.errors == []
    return analysis.incomplete


_PATTERN = {"id": "py1", "embedding": [0.1], "normalized": "x", "language": "python", "pattern": {}}


class TestDetectorGapsAreListed:
    @pytest.mark.parametrize(
        ("broken", "listed"),
        [
            ("", []),
            ("add", ["ChromaDB did not store every pattern"]),
            ("query", ["ChromaDB query failed: RuntimeError"]),
        ],
    )
    async def test_chromadb_calls(self, monkeypatch, broken, listed):
        async def _step(detector):
            await detector._store_patterns_in_chromadb(_collection(broken), [_PATTERN])
            await detector._query_cross_language_matches(_collection(broken), [_PATTERN], [])

        assert await _incomplete_after(monkeypatch, _step) == listed

    async def test_an_unopened_collection(self, monkeypatch):
        monkeypatch.setattr("knowledge.backends.get_async_default_client", AsyncMock(side_effect=RuntimeError(_CAUSE)))

        async def _step(detector):
            await detector._get_chromadb_collection()

        assert await _incomplete_after(monkeypatch, _step) == ["ChromaDB unavailable: RuntimeError"]

    @pytest.mark.parametrize(
        ("answer", "listed"),
        [
            ({"return_value": [[0.1]]}, []),
            ({"return_value": [None]}, ["Some patterns got no embedding"]),
            ({"side_effect": RuntimeError(_CAUSE)}, ["Embedding generation failed: RuntimeError"]),
        ],
    )
    async def test_embeddings(self, monkeypatch, answer, listed):
        monkeypatch.setattr("services.npu_client.generate_embeddings_batch_with_fallback", AsyncMock(**answer))

        async def _step(detector):
            await detector._get_embeddings_batch(["def f(): pass"])

        gaps = await _incomplete_after(monkeypatch, _step)
        assert gaps[: len(listed)] == listed and bool(gaps) == bool(listed)
        assert _CAUSE not in " ".join(gaps)


async def test_a_run_without_the_semantic_comparison_says_so():
    detector = _load_real_detector_class()(use_llm=False, use_cache=False, source_id="A")
    analysis = types.SimpleNamespace(pattern_matches=[])

    await detector._find_all_mismatches(analysis, [], [])

    assert (analysis.pattern_matches, list(detector._failures)) == ([], ["Semantic comparison not run"])


async def test_a_run_without_chromadb_is_stored_with_its_dto_findings(monkeypatch, tmp_path):
    from tasks import cross_language_tasks as task
    from utils import cross_language_runs as runs

    detector = _load_real_detector_class()(project_root=str(tmp_path), use_cache=False, source_id="A")
    # Scan in a thread: a spawned worker cannot import the stand-in package this module loads the detector under.
    scan_globals = sys.modules[type(detector).__module__].run_isolated.__globals__
    monkeypatch.setitem(scan_globals, "_get_pool", AsyncMock(return_value=None))
    mismatch = types.SimpleNamespace(to_dict=lambda: {"field_name": "age"})
    monkeypatch.setattr(detector, "_find_dto_mismatches", AsyncMock(return_value=[mismatch]))
    monkeypatch.setattr("knowledge.backends.get_async_default_client", AsyncMock(side_effect=RuntimeError(_CAUSE)))
    monkeypatch.setattr(task, "_run_detector", lambda *_args: detector.run_analysis())
    monkeypatch.setattr(task, "_scan_root_or_refusal", AsyncMock(return_value=(tmp_path, None)))
    monkeypatch.setattr(runs, "hold_analysis", AsyncMock(return_value=True))
    monkeypatch.setattr(runs, "renewing_claim", MagicMock())

    outcome = await task._analyse("t1", "A", True, False, "now")

    assert outcome.get("status") != "error"
    assert outcome["result"]["dto_mismatches"] == [{"field_name": "age"}]
    assert outcome["result"]["incomplete"] == ["ChromaDB unavailable: RuntimeError"]


# ---------------------------------------------------------------------------
# Detector-level source scoping (real module, loaded under a synthetic package
# so the conftest ``code_intelligence`` stub is left untouched).
# ---------------------------------------------------------------------------
def _load_real_detector_class():
    """Load the real CrossLanguagePatternDetector without importing the heavy
    ``code_intelligence`` package __init__ (which the conftest stubs)."""
    base = Path(__file__).resolve().parents[3] / "code_intelligence" / "cross_language_patterns"
    pkg_name = "_real_clp_12356"

    if pkg_name not in sys.modules:
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(base)]
        pkg.__package__ = pkg_name
        sys.modules[pkg_name] = pkg
        # Load submodules in dependency order so relative imports resolve.
        for sub in ("models", "extractors", "detector"):
            spec = importlib.util.spec_from_file_location(f"{pkg_name}.{sub}", base / f"{sub}.py")
            module = importlib.util.module_from_spec(spec)
            sys.modules[f"{pkg_name}.{sub}"] = module
            spec.loader.exec_module(module)

    return sys.modules[f"{pkg_name}.detector"].CrossLanguagePatternDetector


class TestDetectorSourceScoping:
    """The detector must scope its ChromaDB metadata/query and embedding cache."""

    def test_stored_pattern_metadata_tagged_with_source(self):
        detector_cls = _load_real_detector_class()

        det_a = detector_cls(source_id="A")
        meta = det_a._build_pattern_metadata({"language": "python", "pattern": {"type": "DTO", "name": "User"}})
        assert meta["source_id"] == "A"

        det_default = detector_cls()  # no source_id → "default", never another source's tag
        meta_default = det_default._build_pattern_metadata({"language": "python", "pattern": {}})
        assert meta_default["source_id"] == "default"

    async def test_query_filters_matches_by_source(self):
        detector_cls = _load_real_detector_class()
        det_a = detector_cls(source_id="A")

        captured: dict = {}

        class _FakeCollection:
            async def query(self, query_embeddings, n_results, where):
                captured["where"] = where
                return {"distances": [[]], "ids": [[]]}

        await det_a._query_cross_language_matches(
            _FakeCollection(),
            [{"id": "py1", "embedding": [0.1, 0.2]}],
            [],
        )

        assert captured["where"] == {"$and": [{"language": "typescript"}, {"source_id": "A"}]}

    def test_embedding_cache_key_is_per_source(self):
        detector_cls = _load_real_detector_class()

        det_a = detector_cls(source_id="A")
        det_b = detector_cls(source_id="B")

        assert det_a._embedding_cache_model != det_b._embedding_cache_model
        assert det_a._embedding_cache_model.startswith("nomic-embed-text")
        assert det_a._embedding_cache_model.endswith("A")


class TestDetectorIndexSpace18143:
    """The detector's vectors are stored, so its model is the index's, not the active model (#18143)."""

    def test_a_changed_active_model_does_not_move_the_detector(self):
        from unittest.mock import patch

        detector_cls = _load_real_detector_class()
        with patch("autobot_shared.embedding_model.active_embedding_model", return_value="some-other-model"):
            det = detector_cls(source_id="s")
        assert det.embedding_model == "nomic-embed-text"
        assert det._embedding_cache_model == "nomic-embed-text/768::src::s"
