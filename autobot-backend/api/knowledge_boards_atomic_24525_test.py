# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Creating a board checks and writes in one command (#24525)."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from api import knowledge_boards as boards
from tests.helpers._fake_kb import MinimalFakeKB
from tests.helpers._fake_redis import AsyncHashFakeRedis


class _SlowReads(AsyncHashFakeRedis):
    async def hget(self, name: str, key: str) -> bytes | None:
        value = await super().hget(name, key)
        await asyncio.sleep(0)  # a second create reads here, before the first one writes
        return value


@pytest.mark.asyncio
async def test_two_creates_of_one_board_cannot_both_succeed():
    kb = MinimalFakeKB(_SlowReads())
    request = boards.CreateBoardRequest(name="n", board_id="same")

    with patch.object(boards, "get_or_create_knowledge_base", AsyncMock(return_value=kb)):
        req = type("Req", (), {"app": None})()
        results = await asyncio.gather(
            boards.create_board(request, True, req),
            boards.create_board(request, True, req),
            return_exceptions=True,
        )

    refused = [r for r in results if isinstance(r, HTTPException)]
    assert len(refused) == 1 and refused[0].status_code == 409
