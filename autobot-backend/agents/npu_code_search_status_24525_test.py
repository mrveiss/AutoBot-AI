# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Language set sizes are read in one pipeline (#24525)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from agents.npu_code_search_status import fetch_index_status
from testkit.fake_redis_pipeline import FakeAsyncPipeline


@pytest.mark.asyncio
async def test_language_sizes_come_from_one_pipeline():
    async def _scan_iter(match, count=None):
        for key in ["s:lang:go", "s:lang:python"] if match == "s:lang:*" else []:
            yield key

    pipe = FakeAsyncPipeline(MagicMock(scard=AsyncMock(return_value=4)))
    redis = MagicMock(scan_iter=_scan_iter, scard=AsyncMock())
    redis.pipeline.return_value = pipe

    _, languages, _ = await fetch_index_status(redis, "s:", "cache:")

    assert languages == {"go": 4, "python": 4}
    assert len(pipe.executed) == 1 and len(pipe.executed[0]) == 2
    redis.scard.assert_not_awaited()
