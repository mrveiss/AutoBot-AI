# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The system validator reaches the one hybrid search through the knowledge base (#17599, #18369)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from constants.threshold_constants import CategoryDefaults
from utils.system_validator import SystemValidator


def _asks_for_hybrid(search: AsyncMock) -> bool:
    """``limit=`` selects the path of ``search()`` that honours ``mode``; without it the mode is ignored."""
    if search.await_count != 1:
        return False
    asked = search.await_args.kwargs
    return asked.get("limit", 0) > 0 and asked.get("mode") == CategoryDefaults.SEARCH_MODE_HYBRID


@pytest.mark.asyncio
async def test_the_validator_asks_the_knowledge_base_for_a_hybrid_search(monkeypatch):
    kb = MagicMock(index=object())
    kb.search = AsyncMock(return_value={"results": []})
    validator = SystemValidator()
    monkeypatch.setattr(validator, "_init_hybrid_search_kb", AsyncMock(return_value=kb))

    await validator.validate_hybrid_search()

    assert _asks_for_hybrid(kb.search), kb.search.await_args


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "asked",
    [{"mode": CategoryDefaults.SEARCH_MODE_HYBRID}, {"limit": 5}, {"limit": 5, "mode": "semantic"}],
    ids=["no-limit", "no-mode", "another-mode"],
)
async def test_contrast_a_call_that_misses_the_hybrid_path_is_seen(asked):
    search = AsyncMock(return_value={"results": []})
    await search("text", **asked)
    assert not _asks_for_hybrid(search)
