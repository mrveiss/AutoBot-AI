# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for EssentialStoryGenerator (#3787)."""

# ---------------------------------------------------------------------------
# Stub out heavy optional imports before any project module is loaded.
# We use importlib to load essential_story.py directly, bypassing the
# memory package __init__ (which pulls in aiosqlite, ssot_config, etc.).
# ---------------------------------------------------------------------------
import asyncio
import contextlib
import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.token_count import estimate_fast
from knowledge.ownership import KnowledgeOwnership
from knowledge.search_filters import kb_principal

# #11796: snapshot sys.modules before the stub bootstrap.  The stubs below
# leaked (e.g. a bare "knowledge._composed" stub broke the real knowledge
# package's lazy `from knowledge import KnowledgeBase` for every test module
# collected afterwards in a whole-dir run).  Everything is rolled back right
# after the module under test is loaded; tests only use _es_mod directly
# (patch.object), never sys.modules lookups.
_PRE_BOOTSTRAP_MODULES = dict(sys.modules)


def _stub(name: str, attrs: dict = None, is_pkg: bool = False):
    """Register a lightweight stub module in sys.modules."""
    mod = types.ModuleType(name)
    if is_pkg:
        mod.__path__ = []
    if attrs:
        for k, v in attrs.items():
            setattr(mod, k, v)
    sys.modules.setdefault(name, mod)
    return mod


_stub("autobot_shared", is_pkg=True)
_stub("autobot_shared.redis_client")
_stub("autobot_shared.ssot_config", {"config": MagicMock()})
_stub("constants", is_pkg=True)
_stub("constants.ttl_constants", {"TTL_5_MINUTES": 300})
_stub("knowledge", is_pkg=True)
_stub("knowledge._composed")


def _load_essential_story():
    """Load memory/essential_story.py directly, bypassing memory/__init__."""
    _stub("memory", is_pkg=True)
    src = Path(__file__).parent.parent.parent / "memory" / "essential_story.py"
    spec = importlib.util.spec_from_file_location("memory.essential_story", src)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["memory.essential_story"] = mod
    spec.loader.exec_module(mod)
    return mod


_es_mod = _load_essential_story()
EssentialStoryGenerator = _es_mod.EssentialStoryGenerator

# #11796: capture the knowledge._composed module the bootstrap left in
# sys.modules — _patch_get_kb() re-inserts it per-test so the lazy
# `from knowledge._composed import get_knowledge_base` inside
# _fetch_top_facts resolves to the patched stub.
_composed_stub = sys.modules["knowledge._composed"]


def _patch_get_kb(mock_kb):
    """Patch get_knowledge_base for the duration of one test (#11796).

    #18073: the scan reads the store through ``get_facts_page``; it is served from ``mock_kb.facts``
    in pages of 50 (cursor = next offset, 0 when done), so every read walks more than one page.
    """
    stack = contextlib.ExitStack()
    facts = list(getattr(mock_kb, "facts", []))

    async def _page(_kb, cursor=0, count=100, collection=None):
        end = cursor + 50
        return (end if end < len(facts) else 0), facts[cursor:end]

    stack.enter_context(patch.object(_es_mod, "get_facts_page", _page))
    stack.enter_context(patch.dict(sys.modules, {"knowledge._composed": _composed_stub}))
    stack.enter_context(
        patch.object(
            _composed_stub,
            "get_knowledge_base",
            AsyncMock(return_value=mock_kb),
            create=True,
        )
    )
    return stack


# #11796: restore the pre-bootstrap sys.modules state (see snapshot above) so
# no stub leaks into later-collected test modules.  Tests patch attributes on
# _es_mod directly (patch.object), so no sys.modules entry is needed.
for _k in list(sys.modules):
    if _k not in _PRE_BOOTSTRAP_MODULES:
        del sys.modules[_k]
    elif sys.modules[_k] is not _PRE_BOOTSTRAP_MODULES[_k]:
        sys.modules[_k] = _PRE_BOOTSTRAP_MODULES[_k]
del _PRE_BOOTSTRAP_MODULES

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_YAML_CONTENT = """
models:
  default:
    name: small-model
    context_window_tokens: 8192
    essential_story_tokens: 300
  big-model:
    context_window_tokens: 128000
    essential_story_tokens: 800
  medium-model:
    context_window_tokens: 32768
    essential_story_tokens: 600
token_estimation:
  chars_per_token: 4
  safety_margin: 0.9
"""

ALICE = kb_principal({"user_id": "alice"})


def _make_facts(count: int, quality_step: float = 0.1) -> list:
    return [
        {
            "fact_id": f"f{i}",
            "content": f"Fact number {i} with some content to fill tokens.",
            "metadata": {
                "category": f"cat{i % 3}",
                "quality_score": round(count * quality_step - i * quality_step, 2),
                "owner_id": "alice",
                "visibility": "private",
            },
            "timestamp": "2026-01-01T00:00:00",
        }
        for i in range(count)
    ]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestGetTokenBudget:
    @pytest.mark.asyncio
    async def test_reads_explicit_essential_story_tokens(self, tmp_path):
        yaml_file = tmp_path / "context_windows.yaml"
        await asyncio.to_thread(yaml_file.write_text, _YAML_CONTENT, encoding="utf-8")
        gen = EssentialStoryGenerator()
        with patch.object(_es_mod, "_YAML_PATH", yaml_file):
            budget = await gen._get_token_budget("big-model")
        assert budget == 800

    @pytest.mark.asyncio
    async def test_derives_300_for_small_context(self, tmp_path):
        yaml_file = tmp_path / "context_windows.yaml"
        await asyncio.to_thread(
            yaml_file.write_text, "models:\n  tiny:\n    context_window_tokens: 4096\n", encoding="utf-8"
        )
        gen = EssentialStoryGenerator()
        with patch.object(_es_mod, "_YAML_PATH", yaml_file):
            budget = await gen._get_token_budget("tiny")
        assert budget == 300

    @pytest.mark.asyncio
    async def test_derives_600_for_medium_context(self, tmp_path):
        yaml_file = tmp_path / "context_windows.yaml"
        await asyncio.to_thread(
            yaml_file.write_text, "models:\n  mid:\n    context_window_tokens: 32768\n", encoding="utf-8"
        )
        gen = EssentialStoryGenerator()
        with patch.object(_es_mod, "_YAML_PATH", yaml_file):
            budget = await gen._get_token_budget("mid")
        assert budget == 600

    @pytest.mark.asyncio
    async def test_derives_800_for_large_context(self, tmp_path):
        yaml_file = tmp_path / "context_windows.yaml"
        await asyncio.to_thread(
            yaml_file.write_text, "models:\n  large:\n    context_window_tokens: 128000\n", encoding="utf-8"
        )
        gen = EssentialStoryGenerator()
        with patch.object(_es_mod, "_YAML_PATH", yaml_file):
            budget = await gen._get_token_budget("large")
        assert budget == 800

    @pytest.mark.asyncio
    async def test_falls_back_to_default_on_missing_yaml(self, tmp_path):
        missing = tmp_path / "no_such_file.yaml"
        gen = EssentialStoryGenerator()
        with patch.object(_es_mod, "_YAML_PATH", missing):
            budget = await gen._get_token_budget("whatever")
        assert budget == 600  # _DEFAULT_BUDGET


class TestEstimateTokens:
    def test_empty_string(self):
        gen = EssentialStoryGenerator()
        assert gen._estimate_tokens("") == 0

    def test_ten_words(self):
        """#13694: agreement with the canonical estimator, not words * 1.3.

        The old assertion was ``int(10 * 1.3)``. That formula was replaced
        because ``text.split()`` sees one element for a non-space-delimited
        script, so it under-counted CJK by ~26x and JSON by ~19x — and this
        number decides how much of the story fits in the budget.

        Asserted against the shared helper rather than a literal, so it pins
        agreement rather than a second copy of the arithmetic.
        """
        gen = EssentialStoryGenerator()
        text = "one two three four five six seven eight nine ten"

        assert gen._estimate_tokens(text) == estimate_fast(text)

    def test_a_non_space_delimited_script_is_not_under_counted(self):
        """The defect itself, not its arithmetic.

        A value-only test goes green again on any ratio tweak; this one fails
        for the whole class of input the previous formula could not see.
        """
        gen = EssentialStoryGenerator()
        cjk = "\u4e2d\u6587\u5b57\u7b26\u4e32" * 40  # 200 chars, one "word" to split()

        assert len(cjk.split()) == 1, "fixture no longer exercises the defect"
        assert gen._estimate_tokens(cjk) > 10


class TestFetchTopFacts:
    """Tests for _fetch_top_facts.

    _fetch_top_facts lazily does `from knowledge._composed import
    get_knowledge_base` at call time — _patch_get_kb() re-inserts the
    captured bootstrap stub for the duration of one test (#11796: the
    bootstrap no longer leaves stubs in sys.modules).
    """

    @pytest.mark.asyncio
    async def test_sorts_by_quality_desc(self):
        facts = _make_facts(5, quality_step=0.2)
        mock_kb = AsyncMock()
        mock_kb.facts = facts
        mock_kb.ownership_manager = KnowledgeOwnership(None)  # #16665: the real visibility decision

        gen = EssentialStoryGenerator()
        with _patch_get_kb(mock_kb):
            result = await gen._fetch_top_facts(max_tokens=10000, principal=ALICE)

        qualities = [f["metadata"]["quality_score"] for f in result]
        assert qualities == sorted(qualities, reverse=True)

    @pytest.mark.asyncio
    async def test_respects_token_budget(self):
        """Only facts that fit within max_tokens are returned."""
        # Budget maths follows the canonical character estimate (#13694),
        # not the removed words * 1.3 ratio.
        facts = _make_facts(20, quality_step=0.05)
        mock_kb = AsyncMock()
        mock_kb.facts = facts
        mock_kb.ownership_manager = KnowledgeOwnership(None)  # #16665: the real visibility decision

        gen = EssentialStoryGenerator()
        with _patch_get_kb(mock_kb):
            result = await gen._fetch_top_facts(max_tokens=40, principal=ALICE)

        # Each fact is ~13 tokens; 40 tokens allows at most 3
        assert len(result) <= 3

    @pytest.mark.asyncio
    async def test_scan_covers_every_page_not_a_pre_cut_sample(self):
        """#18073 (was #3808): ranking sees all 250 facts across 5 pages, not the first 200 scanned."""
        facts = list(
            reversed(_make_facts(250, quality_step=0.01))
        )  # the best fact is on the LAST page; scores stay distinct after round(.., 2)
        top = max(facts, key=lambda f: f["metadata"]["quality_score"])
        mock_kb = AsyncMock()
        mock_kb.facts = facts
        mock_kb.ownership_manager = KnowledgeOwnership(None)  # #16665: the real visibility decision

        gen = EssentialStoryGenerator()
        with _patch_get_kb(mock_kb):
            result = await gen._fetch_top_facts(max_tokens=100_000, principal=ALICE)

        assert result[0]["fact_id"] == top["fact_id"]

    @pytest.mark.asyncio
    async def test_empty_kb_returns_empty_list(self):
        mock_kb = AsyncMock()
        mock_kb.facts = []
        mock_kb.ownership_manager = KnowledgeOwnership(None)

        gen = EssentialStoryGenerator()
        with _patch_get_kb(mock_kb):
            result = await gen._fetch_top_facts(max_tokens=600, principal=ALICE)

        assert result == []


class TestFormatOutput:
    @pytest.mark.asyncio
    async def test_empty_facts_returns_empty_string(self):
        gen = EssentialStoryGenerator()
        assert await gen._format_output([]) == ""

    @pytest.mark.asyncio
    async def test_includes_header_and_category(self):
        facts = [
            {"content": "AutoBot is great.", "metadata": {"category": "product"}},
            {"content": "Redis is fast.", "metadata": {"category": "tech"}},
        ]
        gen = EssentialStoryGenerator()
        output = await gen._format_output(facts)
        assert output.startswith("## Essential Context")
        assert "[product] AutoBot is great." in output
        assert "[tech] Redis is fast." in output

    @pytest.mark.asyncio
    async def test_fact_with_no_category_defaults_to_general(self):
        facts = [{"content": "Some fact.", "metadata": {}}]
        gen = EssentialStoryGenerator()
        output = await gen._format_output(facts)
        assert "[general] Some fact." in output

    @pytest.mark.asyncio
    async def test_facts_with_empty_content_skipped(self):
        facts = [
            {"content": "", "metadata": {"category": "x"}},
            {"content": "Valid fact.", "metadata": {"category": "y"}},
        ]
        gen = EssentialStoryGenerator()
        output = await gen._format_output(facts)
        assert "[x]" not in output
        assert "[y] Valid fact." in output


class TestGenerate:
    @pytest.mark.asyncio
    async def test_returns_empty_string_on_kb_error(self):
        gen = EssentialStoryGenerator()
        # Patch _get_story to return None (miss) then _fetch_top_facts raises
        with (
            patch.object(_es_mod, "_trusted_epoch", AsyncMock(return_value="e1")),
            patch.object(gen, "_get_story", AsyncMock(return_value=None)),
            patch.object(gen, "_fetch_top_facts", AsyncMock(side_effect=RuntimeError("KB unavailable"))),
        ):
            result = await gen.generate(model_name="test-model", principal=ALICE)
        assert result == ""

    @pytest.mark.asyncio
    async def test_cache_hit_skips_regeneration(self, tmp_path):
        # The cache key embeds the KB ACL epoch, so a hit within the epoch needs no fetch, no format and
        # no rewrite (the old fingerprint layer fetched facts on every hit just to compute its key).
        gen = EssentialStoryGenerator()
        cached_story = "## Essential Context\n[x] cached"

        with (
            patch.object(_es_mod, "_trusted_epoch", AsyncMock(return_value="e1")),
            patch.object(gen, "_fetch_top_facts", AsyncMock(side_effect=AssertionError("no fetch on a hit"))),
            patch.object(gen, "_get_story", AsyncMock(return_value=cached_story)),
            patch.object(
                gen,
                "_format_output",
                AsyncMock(side_effect=AssertionError("format should not be called on cache hit")),
            ),
            patch.object(
                gen,
                "_set_story",
                AsyncMock(side_effect=AssertionError("cache should not be rewritten on cache hit")),
            ),
        ):
            result = await gen.generate(model_name="big-model", principal=ALICE)

        assert result == cached_story

    @pytest.mark.asyncio
    async def test_cache_miss_calls_kb_and_writes_cache(self, tmp_path):
        yaml_file = tmp_path / "cw.yaml"
        await asyncio.to_thread(yaml_file.write_text, _YAML_CONTENT, encoding="utf-8")

        facts = _make_facts(2, quality_step=0.5)
        set_story_mock = AsyncMock()

        gen = EssentialStoryGenerator()
        with (
            patch.object(_es_mod, "_YAML_PATH", yaml_file),
            patch.object(_es_mod, "_trusted_epoch", AsyncMock(return_value="e1")),
            patch.object(gen, "_get_story", AsyncMock(return_value=None)),
            patch.object(gen, "_fetch_top_facts", AsyncMock(return_value=facts)),
            patch.object(gen, "_set_story", set_story_mock),
        ):
            result = await gen.generate(model_name="big-model", principal=ALICE)

        assert "## Essential Context" in result
        set_story_mock.assert_called_once()

    @pytest.mark.asyncio
    async def test_generate_never_raises(self):
        gen = EssentialStoryGenerator()
        # Simulate a failure deep in the pipeline
        with patch.object(gen, "_get_token_budget", AsyncMock(side_effect=Exception("boom"))):
            result = await gen.generate(model_name="broken-model")
        assert result == ""
