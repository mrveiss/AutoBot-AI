# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for SkillRouterSkill (skill-router meta-skill)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from skills.base_skill import SkillManifest
from skills.builtin.skill_router import SkillRouterSkill, _score_skill, _tokenize  # nosemgrep: skill-no-sibling-import
from skills.manager import SkillManager


def _make_manager() -> MagicMock:
    manager = MagicMock(spec=SkillManager)
    manager.auto_enable = AsyncMock(return_value={"success": True})
    return manager


def _make_manifest(name, description, tags, tools):
    return SkillManifest(
        name=name,
        version="1.0.0",
        description=description,
        author="mrveiss",
        category="test",
        tags=tags,
        tools=tools,
    )


def _make_skill_dict(name, description, tags, tools):
    """Build the dict format returned by registry.list_skills()."""
    return {
        "name": name,
        "description": description,
        "tags": tags,
        "tools": tools,
        "status": "available",
        "enabled": False,
    }


def test_tokenize_splits_on_non_word():
    assert _tokenize("analyze this PDF document") == {
        "analyze",
        "this",
        "pdf",
        "document",
    }


def test_tokenize_handles_kebab_and_underscore():
    assert "browser" in _tokenize("browser-automation")
    assert "automation" in _tokenize("browser-automation")
    assert "code" in _tokenize("code_review")


def test_score_skill_matches_tags():
    manifest = _make_manifest(
        name="document-analysis",
        description="Analyze documents",
        tags=["document", "pdf", "analysis"],
        tools=["analyze_doc"],
    )
    score = _score_skill({"pdf", "document"}, manifest)
    assert score == 9.0


def test_score_skill_tag_and_name_weighted_higher_than_description():
    manifest_good = _make_manifest(
        name="pdf-tool",
        description="General purpose tool",
        tags=["pdf"],
        tools=["process"],
    )
    manifest_weak = _make_manifest(
        name="general-tool",
        description="This tool handles pdf documents",
        tags=["general"],
        tools=["process"],
    )
    score_good = _score_skill({"pdf"}, manifest_good)
    score_weak = _score_skill({"pdf"}, manifest_weak)
    assert score_good > score_weak


def test_score_skill_zero_for_no_match():
    manifest = _make_manifest(
        name="calendar-integration",
        description="Manage calendar events",
        tags=["calendar", "events"],
        tools=["create_event"],
    )
    score = _score_skill({"browser", "scrape", "web"}, manifest)
    assert score == 0.0


@pytest.mark.asyncio
async def test_llm_rerank_parses_json_response():
    """_llm_rerank should parse skill name and reason from LLM JSON."""
    mock_response = MagicMock()
    mock_response.content = '{"skill": "document-analysis", "reason": "PDF task"}'
    mock_response.error = None

    candidates = [
        {
            "name": "document-analysis",
            "description": "Analyze docs",
            "tags": [],
            "tools": [],
        },
        {
            "name": "browser-automation",
            "description": "Browse web",
            "tags": [],
            "tools": [],
        },
    ]

    # #7398: production uses `get_llm_service()` (factory) not `LLMInterface` directly.
    with patch("skills.builtin.skill_router.get_llm_service") as mock_get_llm:
        instance = MagicMock()
        # #7398: production calls `llm.chat(...)` (not `chat_completion`).
        instance.chat = AsyncMock(return_value=mock_response)
        mock_get_llm.return_value = instance

        skill = SkillRouterSkill()
        name, reason = await skill._llm_rerank("analyze this pdf", candidates)

    assert name == "document-analysis"
    assert reason == "PDF task"


@pytest.mark.asyncio
async def test_llm_rerank_handles_markdown_code_block():
    """_llm_rerank should extract JSON from ```json ... ``` blocks."""
    mock_response = MagicMock()
    mock_response.content = '```json\n{"skill": "code-review", "reason": "code task"}\n```'
    mock_response.error = None

    candidates = [
        {"name": "code-review", "description": "Review code", "tags": [], "tools": []},
    ]

    # #7398: production uses `get_llm_service()` (factory) not `LLMInterface` directly.
    with patch("skills.builtin.skill_router.get_llm_service") as mock_get_llm:
        instance = MagicMock()
        # #7398: production calls `llm.chat(...)` (not `chat_completion`).
        instance.chat = AsyncMock(return_value=mock_response)
        mock_get_llm.return_value = instance

        skill = SkillRouterSkill()
        name, reason = await skill._llm_rerank("review my code", candidates)

    assert name == "code-review"
    assert reason == "code task"


@pytest.mark.asyncio
async def test_find_skill_enables_best_match_via_llm():
    """find_skill should enable the LLM-chosen winner and return it."""
    mock_llm_response = MagicMock()
    mock_llm_response.content = '{"skill": "document-analysis", "reason": "PDF task"}'
    mock_llm_response.error = None

    mock_registry = MagicMock()
    mock_registry.get_routing_index.return_value = None
    mock_registry.list_skills.return_value = [
        _make_skill_dict(
            "document-analysis",
            "Analyze documents",
            ["document", "pdf"],
            ["analyze_doc"],
        ),
        _make_skill_dict("browser-automation", "Automate browser", ["browser", "web"], ["browse"]),
    ]
    manager = _make_manager()

    with (
        patch("skills.builtin.skill_router.get_skill_manager", return_value=manager),
        patch("skills.builtin.skill_router.get_skill_registry", return_value=mock_registry),
        patch("skills.builtin.skill_router.get_llm_service") as mock_get_llm,
    ):
        # #7398: production uses `get_llm_service()` factory; mock returns instance.
        instance = MagicMock()
        mock_get_llm.return_value = instance
        instance.chat = AsyncMock(return_value=mock_llm_response)

        skill = SkillRouterSkill()
        skill.apply_config({"top_k": 5, "auto_enable": True})
        result = await skill.execute("find_skill", {"task": "analyze this pdf document"})

    assert result["success"] is True
    assert result["enabled_skill"] == "document-analysis"
    assert result["method"] == "llm"
    assert "reason" in result
    assert len(result["candidates"]) > 0
    manager.auto_enable.assert_awaited_once_with("document-analysis")


@pytest.mark.asyncio
async def test_find_skill_falls_back_to_keyword_on_llm_error():
    """If LLM fails, use the top keyword-scored skill."""
    mock_registry = MagicMock()
    mock_registry.get_routing_index.return_value = None
    mock_registry.list_skills.return_value = [
        _make_skill_dict(
            "document-analysis",
            "Analyze documents",
            ["document", "pdf"],
            ["analyze_doc"],
        ),
        _make_skill_dict("browser-automation", "Automate browser", ["browser"], ["browse"]),
    ]
    manager = _make_manager()

    with (
        patch("skills.builtin.skill_router.get_skill_manager", return_value=manager),
        patch("skills.builtin.skill_router.get_skill_registry", return_value=mock_registry),
        patch("skills.builtin.skill_router.get_llm_service") as mock_get_llm,
    ):
        # #7398: production uses `get_llm_service()` factory; mock returns instance.
        instance = MagicMock()
        mock_get_llm.return_value = instance
        instance.chat = AsyncMock(side_effect=Exception("LLM timeout"))

        skill = SkillRouterSkill()
        skill.apply_config({"top_k": 5, "auto_enable": True})
        result = await skill.execute("find_skill", {"task": "analyze this pdf document"})

    assert result["success"] is True
    assert result["enabled_skill"] == "document-analysis"
    assert result["method"] == "keyword_fallback"


@pytest.mark.asyncio
async def test_find_skill_dry_run_does_not_enable():
    """dry_run=True should return result without calling enable_skill."""
    mock_llm_response = MagicMock()
    mock_llm_response.content = '{"skill": "document-analysis", "reason": "test"}'
    mock_llm_response.error = None

    mock_registry = MagicMock()
    mock_registry.get_routing_index.return_value = None
    mock_registry.list_skills.return_value = [
        _make_skill_dict(
            "document-analysis",
            "Analyze documents",
            ["document", "pdf"],
            ["analyze_doc"],
        ),
    ]

    manager = _make_manager()

    with (
        patch("skills.builtin.skill_router.get_skill_manager", return_value=manager),
        patch("skills.builtin.skill_router.get_skill_registry", return_value=mock_registry),
        patch("skills.builtin.skill_router.get_llm_service") as mock_get_llm,
    ):
        # #7398: production uses `get_llm_service()` factory; mock returns instance.
        instance = MagicMock()
        mock_get_llm.return_value = instance
        instance.chat = AsyncMock(return_value=mock_llm_response)

        skill = SkillRouterSkill()
        skill.apply_config({"top_k": 5, "auto_enable": True})
        result = await skill.execute("find_skill", {"task": "analyze pdf", "dry_run": True})

    assert result["success"] is True
    manager.auto_enable.assert_not_awaited()


@pytest.mark.asyncio
async def test_find_skill_requires_task_param():
    """find_skill with no task returns error."""
    skill = SkillRouterSkill()
    result = await skill.execute("find_skill", {})
    assert result["success"] is False
    assert "task" in result["error"].lower()


@pytest.mark.asyncio
async def test_find_skill_no_skills_registered():
    """find_skill returns error when registry is empty and no build-skill available."""
    mock_registry = MagicMock()
    mock_registry.get_routing_index.return_value = None
    mock_registry.list_skills.return_value = []
    mock_registry.get.return_value = None

    # #14406: the gap-fill path emits `agent_capability_gap` instead of naming
    # the build skill, so "nothing to delegate to" is now "nothing dispatchable".
    with (
        patch("skills.builtin.skill_router.get_skill_registry", return_value=mock_registry),
        patch("skills.trigger_dispatcher.emit_skill_trigger", new=AsyncMock(return_value=[])),
    ):
        skill = SkillRouterSkill()
        result = await skill.execute("find_skill", {"task": "do something"})

    assert result["success"] is False
    assert "dispatchable" in result["error"].lower()


@pytest.mark.asyncio
async def test_find_skill_no_match_delegates_to_autonomous():
    """When no skill matches the task, emit the declared agent_capability_gap trigger."""
    emit = AsyncMock(
        return_value=[
            {
                "success": True,
                "state": "pending_approval",
                "skill_name": "audio-transcriber",
                "message": "Skill queued for approval.",
            }
        ]
    )
    mock_registry = MagicMock()
    mock_registry.get_routing_index.return_value = None
    mock_registry.list_skills.return_value = [
        _make_skill_dict(
            "calendar-integration",
            "Manage calendar events",
            ["calendar"],
            ["create_event"],
        ),
    ]
    mock_registry.get.return_value = None  # skill-researcher not registered

    with (
        patch("skills.builtin.skill_router.get_skill_registry", return_value=mock_registry),
        patch("skills.trigger_dispatcher.emit_skill_trigger", new=emit),
    ):
        skill = SkillRouterSkill()
        skill.apply_config({"top_k": 5, "auto_enable": True})
        result = await skill.execute("find_skill", {"task": "transcribe this audio file"})

    assert result["success"] is True
    assert result["build_triggered"] is True
    assert result["enabled_skill"] is None
    emit.assert_awaited_once_with(
        "agent_capability_gap",
        {
            "capability": "transcribe this audio file",
            "requested_by": "skill-router",
            "context": {},
        },
    )


@pytest.mark.asyncio
async def test_find_skill_no_match_uses_research_context():
    """Research findings should enrich the capability passed to autonomous-skill-development."""
    mock_researcher = MagicMock()
    mock_researcher.execute = AsyncMock(
        return_value={
            "success": True,
            "capability": "voice transcription",
            "sources_consulted": 3,
            "summary": "Converts speech to text",
            "key_libraries": ["whisper"],
            "best_practices": [],
            "common_pitfalls": [],
            "implementation_hints": "Use faster-whisper for speed",
        }
    )
    emit = AsyncMock(return_value=[{"success": True, "state": "pending_approval"}])
    mock_registry = MagicMock()
    mock_registry.get_routing_index.return_value = None
    mock_registry.list_skills.return_value = []
    mock_registry.get.side_effect = lambda name: (mock_researcher if name == "skill-researcher" else None)

    with (
        patch("skills.builtin.skill_router.get_skill_registry", return_value=mock_registry),
        patch("skills.trigger_dispatcher.emit_skill_trigger", new=emit),
    ):
        skill = SkillRouterSkill()
        skill.apply_config({"top_k": 5, "auto_enable": True})
        result = await skill.execute("find_skill", {"task": "voice transcription"})

    assert result["success"] is True
    assert result["research_performed"] is True
    # capability must be enriched with implementation hints
    emitted_params = emit.await_args.args[1]
    assert "faster-whisper" in emitted_params["capability"]
    assert emitted_params["context"].get("implementation_hints") == "Use faster-whisper for speed"


@pytest.mark.asyncio
async def test_find_skill_no_match_dry_run_skips_build():
    """dry_run=True with no matching skill returns info without triggering build."""
    mock_registry = MagicMock()
    mock_registry.get_routing_index.return_value = None
    mock_registry.list_skills.return_value = []

    with patch("skills.builtin.skill_router.get_skill_registry", return_value=mock_registry):
        skill = SkillRouterSkill()
        skill.apply_config({"top_k": 5, "auto_enable": True})
        result = await skill.execute("find_skill", {"task": "transcribe audio", "dry_run": True})

    assert result["success"] is True
    assert result["dry_run"] is True
    assert result["build_triggered"] is False
    mock_registry.get.assert_not_called()
