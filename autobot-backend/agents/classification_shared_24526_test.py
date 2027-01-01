# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Both classification agents map agents, check the keywords and fall back through one home (#24526)."""

import pytest

from agents.classification_agent import ClassificationAgent, map_suggested_agents, resolve_llm_complexity
from agents.gemma_classification_agent import GemmaClassificationAgent
from autobot_types import TaskComplexity


def test_suggested_names_are_mapped_and_what_is_not_text_is_dropped():
    answer = {"suggested_agents": ["browser", None, "Research", "custom_agent", "security"]}

    assert map_suggested_agents(answer) == ["research_agent", "custom_agent", "security_scanner"]
    assert map_suggested_agents(answer, limit=3) == ["research_agent"]
    assert map_suggested_agents({}) == ["orchestrator"]


@pytest.mark.parametrize(
    ("trust_below", "expected"),
    [(0.6, (TaskComplexity.SIMPLE, 0.65)), (0.7, (TaskComplexity.COMPLEX, 0.6))],
)
def test_each_agent_keeps_its_own_threshold(trust_below, expected):
    answer = {"complexity": "SIMPLE", "confidence": 0.65}

    resolved = resolve_llm_complexity(answer, TaskComplexity.COMPLEX, trust_below=trust_below, default_confidence=0.8)

    assert resolved == expected


@pytest.mark.parametrize(
    ("agent", "steps", "risk", "model_used"),
    [(ClassificationAgent, 5, "high", None), (GemmaClassificationAgent, 3, "medium", "keyword_classifier")],
    ids=["failsafe", "gemma"],
)
def test_each_agent_keeps_its_own_fallback(agent, steps, risk, model_used):
    result = agent._create_fallback_result(object.__new__(agent), "install it", TaskComplexity.COMPLEX)

    assert (result.estimated_steps, result.context_analysis["risk_level"]) == (steps, risk)
    assert result.context_analysis.get("model_used") == model_used
    assert result.user_approval_needed is True
