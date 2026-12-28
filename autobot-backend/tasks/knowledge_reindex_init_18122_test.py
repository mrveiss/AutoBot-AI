# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#18122: the reindex task reports no stats from a knowledge base that did not initialise."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from tasks import knowledge_tasks


@pytest.mark.asyncio
@pytest.mark.parametrize("initialised", [True, False])
async def test_reindex_stats_need_an_initialised_knowledge_base(initialised: bool) -> None:
    with patch("knowledge_base.KnowledgeBase") as built:
        built.return_value.initialize = AsyncMock(return_value=initialised)
        built.return_value.get_stats = AsyncMock(return_value={"total_facts": 1})
        if initialised:
            assert await knowledge_tasks._reindex_stats() == {"total_facts": 1}
        else:
            with pytest.raises(RuntimeError):
                await knowledge_tasks._reindex_stats()
