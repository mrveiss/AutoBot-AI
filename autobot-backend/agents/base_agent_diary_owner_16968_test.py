# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The turn diary entry is owned by the producer-stamped user, never by forgeable metadata (#16968, #16665)."""

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from agents.base_agent import AgentRequest, LocalAgent, StandardizedAgentResponse


class _Agent(LocalAgent):
    async def process_request(self, request):
        return StandardizedAgentResponse(request_id=request.request_id, agent_type="t", status="success", result=None)

    def get_capabilities(self):
        return []


async def _written_user(request: AgentRequest):
    agent = _Agent("t")
    agent._diary = MagicMock(write=AsyncMock())
    agent._publish_completion_observation = AsyncMock()
    await agent._tracked_process(request, "task", datetime.now(tz=timezone.utc), None)
    await asyncio.sleep(0)  # let the fire-and-forget write run
    assert agent._diary.write.await_count == 1, "the turn reached its diary write"
    return agent._diary.write.await_args.kwargs["user_id"]


def _request(**kw) -> AgentRequest:
    return AgentRequest(request_id="r", agent_type="t", action="a", payload={}, **kw)


@pytest.mark.asyncio
async def test_forged_metadata_user_does_not_own_the_diary_entry():
    assert await _written_user(_request(metadata={"user_id": "victim"})) is None


@pytest.mark.asyncio
async def test_producer_user_owns_the_diary_entry_over_forged_metadata():
    assert await _written_user(_request(user_id="real", metadata={"user_id": "victim"})) == "real"
