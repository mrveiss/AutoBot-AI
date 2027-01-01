# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who a knowledge fact reaches, on eleven chat and agent grounding paths (#16654, #16664).

One table, path by reader by fact: a private fact grounds its owner only, never another user or an
administrator; a SYSTEM fact grounds every signed-in user. Each path runs its real code and the real
``KnowledgeOwnership`` decision; the fact store, the model, the agent choice and the audit log are stand-ins.

Only the grounding routes, the orchestrated goal and the research task are given a role. The other paths take
a bare user id, so there an administrator is any other user. The main chat runs with the basic search leg;
``services/rag_service_visibility_16664_test.py`` covers the other legs.
"""

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api.agent import comprehensive_research_task, execute_orchestrated_goal
from api.chat import _enhance_with_knowledge_base
from api.chat_citations import retrieve_citations
from api.schemas_agent_requests import GoalPayload, ResearchTaskRequest
from autobot_shared.ai_lines import VERIFIED_USER_KEY
from chat_workflow.llm_handler import LLMHandlerMixin
from chat_workflow.models import WorkflowSession
from chat_workflow.turn_identity import turn_kb_principal
from services.chat_knowledge_service import ChatKnowledgeService
from services.claim_verifier import ClaimVerifier
from services.rag_config import RAGConfig
from services.rag_service import RAGService
from testkit.read_path_fakes_16665 import PRIVATE_A, SHARED, FakeKB, all_facts
from tests.api.test_knowledge_grounding_visibility_16665 import _ground_response_as, _verify_claim_as
from tools.tool_registry import ToolRegistry

#: Names no category keyword of ``ChatKnowledgeService``: one would limit the main chat to that category.
QUERY = "What is the Redis eviction policy?"
ALICE = {"user_id": "alice", "role": "user"}
BOB = {"user_id": "bob", "role": "user"}
ADMIN = {"user_id": "root", "role": "admin"}


class _OneFactKB(FakeKB):
    """A store holding one fact, returned for any query before visibility is applied."""

    def __init__(self, content: str):
        super().__init__()
        self.fact = next(f for f in all_facts() if f["content"] == content)

    async def search(self, *args, **kwargs):
        return [dict(self.fact)]

    def get_fact(self, fact_id):
        return dict(self.fact) if fact_id == self.fact["id"] else None


def _message():
    return SimpleNamespace(content=QUERY, use_knowledge_base=True)


async def _main_chat(kb, user) -> bool:
    """The chat turn's knowledge block: turn principal, ChatKnowledgeService, RAGService."""
    handler = LLMHandlerMixin.__new__(LLMHandlerMixin)
    rag = RAGService(kb, RAGConfig(enable_advanced_rag=False))
    handler.knowledge_service = ChatKnowledgeService(rag, enable_doc_search=False)
    session = WorkflowSession(session_id="s1", workflow=None)
    principal = turn_kb_principal({VERIFIED_USER_KEY: user["user_id"]})
    context, _, _ = await handler._retrieve_prompt_knowledge(session, QUERY, "m", True, False, principal)
    return kb.fact["content"] in context


async def _citations(kb, user) -> bool:
    return bool(await retrieve_citations(_message(), kb, user["user_id"], "s1"))


async def _ai_stack_chat(kb, user) -> bool:
    context, _ = await _enhance_with_knowledge_base(_message(), kb, user["user_id"])
    return kb.fact["content"] in (context or "")


async def _ground_response(kb, user) -> bool:
    response: Any = await asyncio.to_thread(_ground_response_as, user, kb)
    assert response.status_code == 200
    grounded = bool(response.json()["data"]["verified_claims"])
    assert grounded or kb.fact["content"] not in response.text
    return grounded


async def _verify_claim(kb, user) -> bool:
    response: Any = await asyncio.to_thread(_verify_claim_as, user, kb)
    assert response.status_code == 200
    grounded = response.json()["kb_status"] == "in_kb"
    assert grounded or kb.fact["content"] not in response.text
    return grounded


async def _claim_verifier(kb, user) -> bool:
    found = await ClaimVerifier(kb, AsyncMock()).kb_rag_search(QUERY, user["user_id"])
    assert found is not None
    return kb.fact["content"] in [match.text for match in found.matches]


async def _tool(kb, user, name: str, args: dict) -> bool:
    answer = await ToolRegistry(knowledge_base=kb).execute_tool(name, args, user_id=user["user_id"])
    assert answer["status"] == "success"
    return kb.fact["content"] in answer["result"]


async def _search_tool(kb, user) -> bool:
    return await _tool(kb, user, "search_knowledge_base", {"query": QUERY})


async def _get_fact_tool_by_query(kb, user) -> bool:
    return await _tool(kb, user, "get_fact", {"query": QUERY})


async def _get_fact_tool_by_id(kb, user) -> bool:
    return await _tool(kb, user, "get_fact", {"fact_id": kb.fact["id"]})


async def _orchestrated_goal(kb, user) -> bool:
    """The route reports only whether KB context was built; it does not send the text on yet (#24306)."""
    with (
        patch("api.agent.get_ai_stack_client", AsyncMock(return_value=AsyncMock())),
        patch("api.agent._select_agents_for_goal", AsyncMock(return_value=["research"])),
    ):
        response = await execute_orchestrated_goal(
            payload=GoalPayload.model_validate({"goal": QUERY}),
            request=MagicMock(),
            config=MagicMock(),
            knowledge_base=kb,
            current_user=user,
        )
    return response.data["context_used"]


async def _research_task(kb, user) -> bool:
    ai_client = AsyncMock()
    ai_client.multi_agent_query.return_value = {"result": "ok"}
    with patch("api.agent.get_ai_stack_client", AsyncMock(return_value=ai_client)):
        await comprehensive_research_task(
            request_data=ResearchTaskRequest.model_validate({"research_query": QUERY, "include_web": False}),
            knowledge_base=kb,
            current_user=user,
        )
    return kb.fact["content"] in ai_client.multi_agent_query.await_args.kwargs["query"]


PATHS = [
    _main_chat,
    _citations,
    _ai_stack_chat,
    _ground_response,
    _verify_claim,
    _claim_verifier,
    _search_tool,
    _get_fact_tool_by_query,
    _get_fact_tool_by_id,
    _orchestrated_goal,
    _research_task,
]

CASES = [
    pytest.param(PRIVATE_A, ALICE, True, id="own-private-fact-reaches-owner"),
    pytest.param(PRIVATE_A, BOB, False, id="private-fact-not-to-another-user"),
    pytest.param(PRIVATE_A, ADMIN, False, id="private-fact-not-to-admin"),
    pytest.param(SHARED, ALICE, True, id="system-fact-reaches-alice"),
    pytest.param(SHARED, BOB, True, id="system-fact-reaches-bob"),
    pytest.param(SHARED, ADMIN, True, id="system-fact-reaches-admin"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("content, user, reaches", CASES)
@pytest.mark.parametrize("path", PATHS, ids=lambda path: path.__name__.lstrip("_"))
async def test_a_fact_grounds_only_those_who_may_read_it(path, content, user, reaches):
    # An administrator bypass would be audited first; let that succeed so it shows as a leaked fact.
    with patch("services.audit_logger.audit_log", new=AsyncMock(return_value=True)):
        assert await path(_OneFactKB(content), user) is reaches
