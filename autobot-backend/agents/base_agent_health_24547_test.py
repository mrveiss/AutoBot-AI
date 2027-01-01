# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24547: an agent's health is the answer to a ping, and ``unknown`` without one."""

import pytest

from agents.base_agent import LocalAgent
from autobot_shared.status_enums import AgentStatus


class _SilentAgent(LocalAgent):
    """An agent with no way to be asked."""

    async def process_request(self, request):
        raise NotImplementedError

    def get_capabilities(self):
        return []

    async def is_available(self):
        return True


class _AnsweringAgent(_SilentAgent):
    answer = True

    async def _ping(self):
        return self.answer


@pytest.mark.asyncio
async def test_an_agent_that_cannot_be_asked_reads_unknown():
    health = await _SilentAgent("sample").health_check()

    assert health.status is AgentStatus.UNKNOWN


@pytest.mark.asyncio
@pytest.mark.parametrize(("answer", "status"), [(True, AgentStatus.HEALTHY), (False, AgentStatus.UNHEALTHY)])
async def test_the_ping_answer_decides_the_health(answer, status):
    agent = _AnsweringAgent("sample")
    agent.answer = answer

    assert (await agent.health_check()).status is status
