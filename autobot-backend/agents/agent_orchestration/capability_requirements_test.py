# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A request is refused an agent its originator may not reach, before any agent runs (#16957, #20186)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from a2a.trust_score import TrustCapability, authority_for_level
from agents.agent_orchestration.agent_execution import AgentExecutor, _routed_agent_types
from agents.agent_orchestration.capability_requirements import (
    COMMAND_PERMISSION,
    COMMAND_RUNNING,
    NEEDS_NO_CAPABILITY,
    REQUIRED_CAPABILITY,
    refused_agents,
)
from agents.agent_orchestration.routing import AgentRouter
from agents.agent_orchestration.types import AgentType
from autobot_shared.trust_enums import TrustLevel
from security.authority import TOP, Authority

#: The distributed agents the coordinator registers (coordinator.py, builtin_distributed_agents).
_DISTRIBUTED = {"classification", "npu_code_search"}

LIMITED = authority_for_level(TrustLevel.LIMITED)  # submit_tasks only -- no query_memory
STANDARD = authority_for_level(TrustLevel.STANDARD)


class TestEveryAgentIsClassified:
    def test_every_routable_agent_is_classified_exactly_once(self):
        routable = {t.value for t in AgentType} | _DISTRIBUTED

        tables = [set(REQUIRED_CAPABILITY), set(NEEDS_NO_CAPABILITY), set(COMMAND_RUNNING)]
        assert set().union(*tables) == routable
        assert sum(len(t) for t in tables) == len(routable)

    def test_every_requirement_is_a_real_capability(self):
        assert all(isinstance(c, TrustCapability) for c in REQUIRED_CAPABILITY.values())


class TestRefusedAgents:
    def test_a_system_originator_with_top_authority_reaches_the_store_readers(self):
        assert refused_agents(TOP, list(REQUIRED_CAPABILITY)) == []

    def test_an_originator_nobody_carried_through_holds_nothing(self):
        """#20186: ``None`` no longer allows everything; it fails closed."""
        assert refused_agents(None, ["chat", "rag", "system_commands"]) == ["rag", "system_commands"]

    def test_a_peer_without_query_memory_is_refused_the_memory_readers_only(self):
        assert refused_agents(LIMITED, ["rag", "chat", "research"]) == ["rag", "research"]

    def test_a_peer_with_query_memory_is_refused_nothing(self):
        assert refused_agents(STANDARD, list(REQUIRED_CAPABILITY)) == []


class TestAnUnclassifiedAgentIsRefused:
    """#16969 review: DistributedAgentManager accepts agent types at runtime, so the gate must fail closed."""

    def test_even_the_highest_trust_peer_cannot_reach_an_unclassified_agent(self):
        from a2a.trust_score import authority_for_level

        assert refused_agents(authority_for_level(TrustLevel.TRUSTED), ["plugin_agent"]) == ["plugin_agent"]

    def test_the_refusal_names_it_as_unclassified(self):
        from agents.agent_orchestration.capability_requirements import refusal

        result = refusal(["plugin_agent"])

        assert result["unclassified_agents"] == ["plugin_agent"] and result["missing_capabilities"] == []
        assert "plugin_agent" in result["response"]

    def test_the_control_a_system_originator_with_top_authority_still_reaches_it(self):
        assert refused_agents(TOP, ["plugin_agent"]) == []


def test_a_multi_agent_decision_names_its_secondaries():
    decision = {"primary_agent": AgentType.CHAT, "secondary_agents": [AgentType.RESEARCH]}

    assert _routed_agent_types(decision) == ["chat", "research"]


def _executor(decision=None):
    router = SimpleNamespace(determine_routing=AsyncMock(return_value=decision))
    chat = MagicMock()
    chat.process_chat_message = AsyncMock(return_value={"status": "success", "response": "hi"})
    return AgentExecutor(
        distributed_manager=MagicMock(add_active_task=AsyncMock(), remove_active_task=AsyncMock()),
        router=router,
        get_chat_agent=MagicMock(return_value=chat),
        get_system_commands_agent=MagicMock(),
        get_rag_agent=MagicMock(),
        get_kb_librarian=MagicMock(),
        get_research_agent=MagicMock(),
    )


class TestTheLegacyPath:
    @pytest.mark.asyncio
    async def test_a_memory_route_is_refused_before_it_runs(self):
        executor = _executor({"strategy": "single_agent", "primary_agent": AgentType.RAG})

        result = await executor.process_with_legacy_agents("what do you know", {}, [], authority=LIMITED)

        assert result["status"] == "refused" and result["missing_capabilities"] == ["query_memory"]
        executor._get_kb_librarian.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_secondary_memory_agent_refuses_the_whole_decision(self):
        decision = {
            "strategy": "multi_agent",
            "primary_agent": AgentType.CHAT,
            "secondary_agents": [AgentType.RESEARCH],
        }
        executor = _executor(decision)

        result = await executor.process_with_legacy_agents("q", {}, [], authority=LIMITED)

        assert result["refused_agents"] == ["research"]
        executor._get_chat_agent.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_control_a_route_needing_nothing_runs(self):
        """The refusals above come from the capability, not from a broken executor."""
        executor = _executor({"strategy": "single_agent", "primary_agent": AgentType.CHAT})

        result = await executor.process_with_legacy_agents("hi", {}, [], authority=LIMITED)

        assert result["status"] == "success"


class TestTheDistributedPath:
    @staticmethod
    def _with_agent(executor, agent_type):
        agent = SimpleNamespace(agent_id="a-1", agent_type=agent_type, process_request=AsyncMock())
        executor._select_distributed_agent = AsyncMock(return_value=agent)
        return agent

    @pytest.mark.asyncio
    async def test_a_memory_agent_is_refused_not_fallen_back_from(self):
        executor = _executor()
        agent = self._with_agent(executor, "npu_code_search")

        result = await executor.process_with_distributed_agents("find it", {}, [], None, authority=LIMITED)

        assert result["status"] == "refused"
        agent.process_request.assert_not_awaited()
        executor.distributed_manager.add_active_task.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_system_originator_reaches_it(self):
        executor = _executor()
        agent = self._with_agent(executor, "npu_code_search")
        agent.process_request.return_value = SimpleNamespace(status="success", result={"response": "ok"})

        result = await executor.process_with_distributed_agents("find it", {}, [], None, authority=TOP)

        assert result["status"] == "success"
        agent.process_request.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_runtime_registered_unclassified_agent_is_refused_to_a_peer(self):
        """A plugin agent nobody classified must not reach even a TRUSTED peer unchecked."""
        executor = _executor()
        agent = self._with_agent(executor, "plugin_agent")

        result = await executor.process_with_distributed_agents(
            "anything", {}, [], None, authority=authority_for_level(TrustLevel.TRUSTED)
        )

        assert result["status"] == "refused" and result["unclassified_agents"] == ["plugin_agent"]
        agent.process_request.assert_not_awaited()


COMMAND_HOLDER = Authority(permissions=frozenset({COMMAND_PERMISSION}))


class TestACommandRunningAgentNeedsTheOriginatorsAuthority:
    """#20186: the gate reads the decision, so it holds whichever path chose the agent."""

    def test_no_peer_level_reaches_it_not_even_trusted(self):
        for level in (TrustLevel.LIMITED, TrustLevel.STANDARD, TrustLevel.TRUSTED):
            assert refused_agents(authority_for_level(level), ["system_commands"]) == ["system_commands"]

    def test_top_authority_alone_does_not_suffice_it_must_be_listed(self):
        assert refused_agents(TOP, ["system_commands"]) == ["system_commands"]

    def test_an_originator_listing_the_permission_reaches_it(self):
        assert refused_agents(COMMAND_HOLDER, ["system_commands"]) == []

    def test_the_refusal_names_the_permission_not_an_unclassified_agent(self):
        from agents.agent_orchestration.capability_requirements import refusal

        result = refusal(["system_commands"])

        assert result["command_agents"] == ["system_commands"] and result["unclassified_agents"] == []

    @pytest.mark.asyncio
    async def test_the_quick_pattern_route_is_refused_for_a_peer(self):
        router = AgentRouter(agent_capabilities={AgentType.CHAT: MagicMock()}, llm_interface=MagicMock())
        decision = router.quick_route_analysis("run ls on the server")
        assert decision["primary_agent"] == AgentType.SYSTEM_COMMANDS
        executor = _executor(decision)

        peer = authority_for_level(TrustLevel.TRUSTED)
        result = await executor.process_with_legacy_agents("run ls", {}, [], authority=peer)

        assert result["status"] == "refused" and result["command_agents"] == ["system_commands"]
        executor._get_system_commands_agent.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_model_chosen_secondary_route_is_refused_for_a_peer(self):
        decision = {
            "strategy": "multi_agent",
            "primary_agent": AgentType.CHAT,
            "secondary_agents": [AgentType.SYSTEM_COMMANDS],
        }
        executor = _executor(decision)

        result = await executor.process_with_legacy_agents("q", {}, [], authority=STANDARD)

        assert result["refused_agents"] == ["system_commands"]
        executor._get_chat_agent.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_unknown_originator_is_refused_the_route(self):
        executor = _executor({"strategy": "single_agent", "primary_agent": AgentType.SYSTEM_COMMANDS})

        result = await executor.process_with_legacy_agents("run ls", {}, [], authority=None)

        assert result["status"] == "refused"
