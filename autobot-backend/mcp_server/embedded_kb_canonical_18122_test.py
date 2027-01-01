# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The embedded MCP client resolves the canonical, initialized KB (#18122 D2).

It used to build ``KnowledgeBase(config_manager=config)`` and never await
``initialize()``, handing MCP callers an instance with ``initialized is False``.
"""

import asyncio
import importlib.util
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

_EMBEDDED = (
    Path(__file__).resolve().parents[2]
    / "autobot-infrastructure/shared/mcp/tools/knowledge-base-mcp/autobot_knowledge_mcp/embedded.py"
)


def _client():
    spec = importlib.util.spec_from_file_location("autobot_knowledge_mcp_embedded_18122", _EMBEDDED)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.EmbeddedKnowledgeClient()


@pytest.mark.asyncio
async def test_the_embedded_client_returns_the_canonical_initialized_kb():
    kb = MagicMock(initialized=True)
    with patch("knowledge_factory.get_knowledge_base_async", AsyncMock(return_value=kb)) as accessor:
        client = _client()
        assert await client._ensure_initialized() is kb
        assert await client._ensure_initialized() is kb
    accessor.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_none_accessor_raises_instead_of_a_private_fallback():
    with patch("knowledge_factory.get_knowledge_base_async", AsyncMock(return_value=None)):
        client = _client()
        with pytest.raises(RuntimeError, match="Knowledge base unavailable"):
            await client._ensure_initialized()
    assert client._kb is None


@pytest.mark.asyncio
async def test_concurrent_first_calls_both_get_the_same_kb():
    """Concurrent first calls share one lookup (``SingleFlight``) and get the one canonical KB."""
    kb = MagicMock(initialized=True)

    async def _accessor():
        await asyncio.sleep(0)  # yield so the second caller enters before the first stores
        return kb

    accessor = AsyncMock(side_effect=_accessor)
    with patch("knowledge_factory.get_knowledge_base_async", accessor):
        client = _client()
        first, second = await asyncio.gather(client._ensure_initialized(), client._ensure_initialized())
    assert first is kb and second is kb
    assert client._kb is kb
    accessor.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_cancelled_first_call_does_not_cancel_the_lookup():
    kb = MagicMock(initialized=True)
    started, release = asyncio.Event(), asyncio.Event()

    async def _accessor():
        started.set()
        await release.wait()
        return kb

    accessor = AsyncMock(side_effect=_accessor)
    with patch("knowledge_factory.get_knowledge_base_async", accessor):
        client = _client()
        first = asyncio.create_task(client._ensure_initialized())
        await asyncio.wait_for(started.wait(), timeout=10)
        first.cancel()
        await asyncio.wait((first,))
        second = asyncio.create_task(client._ensure_initialized())
        await asyncio.sleep(0)
        release.set()
        assert await asyncio.wait_for(second, timeout=10) is kb
    accessor.assert_awaited_once()
