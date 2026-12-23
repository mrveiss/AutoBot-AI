# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#19156 review: a failed NPU engine initialize must not be cached as the module singleton."""

from types import SimpleNamespace
from unittest import mock

import pytest

import npu_semantic_search as mod
from npu_semantic_search import NPUSemanticSearch


def _patch_engine_deps(accessor):
    """Patch the globals `initialize` reads (resolved via __globals__, immune to module reloads)."""
    g = NPUSemanticSearch.initialize.__globals__
    return mock.patch.dict(
        g,
        {
            "get_knowledge_base_async": accessor,
            "get_ai_accelerator": mock.AsyncMock(return_value=object()),
        },
    )


@pytest.mark.asyncio
async def test_failed_initialize_is_not_cached_and_next_call_retries():
    """#19156, restated on the #23426 factory: a failed build caches nothing and the next call retries."""
    getter = mod.get_npu_search_engine
    kb = SimpleNamespace(vector_store=object())
    accessor = mock.AsyncMock(side_effect=[None, kb])
    await getter.reset()

    with (
        _patch_engine_deps(accessor),
        mock.patch.object(NPUSemanticSearch, "__init__", lambda self: setattr(self, "use_gpu_search", False)),
        mock.patch.object(NPUSemanticSearch, "_initialize_chromadb", mock.AsyncMock()),
        mock.patch.object(NPUSemanticSearch, "_test_npu_connectivity", mock.AsyncMock()),
    ):
        try:
            with pytest.raises(RuntimeError, match="unavailable"):
                await getter()
            assert getter.peek() is None
            assert getter.peek.last_error() == "RuntimeError"

            engine = await getter()
            assert engine.knowledge_base is kb
            assert getter.peek() is engine
            assert await getter() is engine
        finally:
            await getter.reset()

    assert accessor.await_count == 2
