# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Callers that choose a model reach the provider with it, through the real ``LLMService.chat`` (#21181).

``chat`` takes ``model_name``; a ``model`` keyword lands in ``**kwargs`` and ``LLMRequest`` refuses it. Only the
real service shows that: a mock of ``chat`` accepts either.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.autoresearch.config import AutoResearchConfig
from services.autoresearch.meta_agent import MetaAgent
from services.knowledge.kb_synthesizer import KBSynthesizer
from testkit.provider_switch_fakes import chains, llm_service, registry
from testkit.real_llm_service import load_real_llm_service


@pytest.fixture
def llm(monkeypatch):
    """The real service over a stub provider, and the ``(provider, model)`` calls that reached it."""
    module = load_real_llm_service()
    monkeypatch.setattr(module, "get_fallback_chain_manager", lambda: chains())
    stub = registry()
    return SimpleNamespace(service=llm_service(module, stub), calls=stub.calls)


def test_the_meta_agent_asks_for_its_configured_model(llm):
    agent = MetaAgent(config=AutoResearchConfig(meta_agent_llm_model="meta-model"), llm_service=llm.service)

    assert asyncio.run(agent._call_llm("improve this")) == "alpha"
    assert llm.calls == [("alpha", "meta-model")]


def test_the_synthesizer_asks_for_the_collection_s_model(llm, tmp_path):
    document = tmp_path / "doc.md"
    document.write_text("Architecture notes.", encoding="utf-8")
    collection = SimpleNamespace(
        name="c",
        synthesis_model="synthesis-model",
        synthesis_target="",
        prompt_template="{documents}",
        prompt_variants=[],
    )
    synthesizer = KBSynthesizer(llm.service, provenance_log=SimpleNamespace(log_run=AsyncMock()))
    synthesizer._index_documents = AsyncMock()
    synthesizer._run_analyzer = AsyncMock()

    asyncio.run(synthesizer._synthesize_cluster([str(document)], collection))

    assert llm.calls[:1] == [("alpha", "synthesis-model")]
