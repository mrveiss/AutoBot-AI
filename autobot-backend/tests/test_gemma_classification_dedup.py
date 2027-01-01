# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""
The dedup cache key and batch classify of ``GemmaClassificationAgent`` — Issue #8164.

The methods are the real ones; the model call (``classify_request``) is the stand-in.
The agent is made without ``__init__``, which needs the provider configuration and Redis.
"""

import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agents.gemma_classification_agent import GemmaClassificationAgent
from autobot_types import TaskComplexity


def _agent(classify) -> GemmaClassificationAgent:
    agent = object.__new__(GemmaClassificationAgent)
    agent.classify_request = classify
    return agent


def _answering(complexity: dict | None = None) -> AsyncMock:
    async def classify(message):
        return SimpleNamespace(complexity=(complexity or {}).get(message, "simple"))

    return AsyncMock(side_effect=classify)


def test_classify_cache_key_includes_sha256():
    message = "What is Docker?"
    digest = hashlib.sha256(message.encode("utf-8")).hexdigest()[:24]
    assert _agent(None)._classify_cache_key(message) == f"gemma_classify:{digest}"


def test_classify_cache_key_unique_per_message():
    assert _agent(None)._classify_cache_key("A") != _agent(None)._classify_cache_key("B")


@pytest.mark.asyncio
async def test_classify_multiple_deduplicates():
    """5 identical messages should result in only 1 call to classify_request."""
    classify = _answering()

    results = await _agent(classify).classify_multiple(["What is Docker?"] * 5)

    assert len(results) == 5
    assert classify.await_count == 1, "Dedup must reduce 5 identical messages to 1 LLM call"


@pytest.mark.asyncio
async def test_classify_multiple_preserves_order():
    """Results must be in the same order as input messages."""
    classify = _answering({"Install nginx on Ubuntu": "complex"})
    messages = ["Install nginx on Ubuntu", "What is Docker?", "Install nginx on Ubuntu", "Hello world"]

    results = await _agent(classify).classify_multiple(messages)

    assert [result.complexity for result in results] == ["complex", "simple", "complex", "simple"]


@pytest.mark.asyncio
async def test_classify_multiple_empty():
    assert await _agent(None).classify_multiple([]) == []


@pytest.mark.asyncio
async def test_classify_multiple_unique_messages():
    """N distinct messages should each be classified once."""
    classify = _answering()

    results = await _agent(classify).classify_multiple([f"message {i}" for i in range(4)])

    assert len(results) == 4
    assert classify.await_count == 4


@pytest.mark.asyncio
async def test_classify_multiple_answers_a_failed_message_with_the_fallback():
    """One failed model call does not fail the batch."""

    async def classify(message):
        if message == "broken":
            raise RuntimeError("model down")
        return SimpleNamespace(complexity="complex")

    agent = _agent(classify)
    fallback = SimpleNamespace(complexity="fallback")
    agent._create_fallback_result = lambda message, complexity: (
        fallback if complexity is TaskComplexity.SIMPLE else None
    )

    results = await agent.classify_multiple(["fine", "broken"])

    assert [result.complexity for result in results] == ["complex", "fallback"]
