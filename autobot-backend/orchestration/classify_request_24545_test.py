# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Both orchestrator callers reach the real classifier, and a simple request stays simple (#24545)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import agents.gemma_classification_agent as gemma
import config.manager
from autobot_types import ClassificationAvailability, ClassificationState, TaskComplexity
from llm_shared.models import LLMResponse
from orchestration import orchestrator_legacy_api
from orchestrator import OrchestrationMode, Orchestrator
from workflow_classifier import WorkflowClassifier

_REQUEST = "hello there"


def _classifier(monkeypatch):
    """The real agent; only its model call and its stores are stubbed."""
    monkeypatch.setattr(gemma, "get_async_redis_client", AsyncMock(return_value=None))
    agent = object.__new__(gemma.GemmaClassificationAgent)
    agent.keyword_classifier = object.__new__(WorkflowClassifier)
    agent.keyword_classifier.redis_client = None
    agent._gemma_classify = AsyncMock(return_value={"complexity": "simple", "confidence": 0.9})
    return agent


async def test_the_verdict_of_a_simple_request_is_simple(monkeypatch):
    orchestrator = object.__new__(Orchestrator)
    orchestrator.classification_agent = _classifier(monkeypatch)
    orchestrator.classification_availability = ClassificationAvailability.AVAILABLE
    orchestrator.classification_detail = None
    orchestrator._classification_fallback_logged = False

    verdict = await orchestrator.classify_request_complexity_verdict(_REQUEST)

    assert verdict.state is ClassificationState.CLASSIFIED
    assert verdict.complexity is TaskComplexity.SIMPLE


async def test_a_simple_request_is_answered_by_the_default_model(monkeypatch):
    monkeypatch.setattr(orchestrator_legacy_api, "get_task_tracker", MagicMock())
    manager = SimpleNamespace(get_default_llm_model=lambda: "fast-model")
    monkeypatch.setattr(config.manager, "get_config_manager", lambda: manager)
    chat = AsyncMock(return_value=LLMResponse(content="hi", model="fast-model", provider="ollama"))
    owner = orchestrator_legacy_api._DeprecatedRequestMixin()
    owner.classification_agent = _classifier(monkeypatch)
    owner.llm_service = SimpleNamespace(chat=chat)
    owner.config = SimpleNamespace(orchestrator_llm_model="planning-model")
    owner.metrics = {"tasks_completed": 0, "total_processing_time": 0.0, "tasks_failed": 0}

    response = await owner.process_user_request(_REQUEST, mode=OrchestrationMode.SIMPLE)

    assert response["success"] is True
    assert response["classification"]["complexity"] == "simple"
    assert response["model_used"] == "fast-model"
    assert "context" not in chat.await_args.kwargs  # LLMRequest has no such field
