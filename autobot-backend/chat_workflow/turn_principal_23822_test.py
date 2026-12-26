# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A prompt holds only its own turn's knowledge facts, memory summary and company text (#23822)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.ai_lines import VERIFIED_COMPANY_KEY, VERIFIED_USER_KEY
from chat_workflow.llm_handler import LLMHandlerMixin
from knowledge.search_filters import SYSTEM_SCOPE

pytestmark = pytest.mark.asyncio


def _context(user: str) -> dict:
    return {VERIFIED_USER_KEY: f"user-{user}", VERIFIED_COMPANY_KEY: f"company-{user}"}


class _Seen:
    """What each reader was asked as, in the order it was asked."""

    def __init__(self):
        self.knowledge: list = []
        self.summary: list = []
        self.tiered: list = []

    async def retrieve(self, principal, **_kwargs):
        self.knowledge.append(principal)
        intent = SimpleNamespace(intent=SimpleNamespace(value="question"), reasoning="")
        return f"facts of {getattr(principal, 'user_id', 'nobody')}", [], intent, None

    async def generate(self, model_name, principal):
        self.summary.append(principal)
        return f"summary of {getattr(principal, 'user_id', 'nobody')}"

    async def build(self, *, principal, owner, **_kwargs):
        self.tiered.append((principal, owner))
        return f"layers of {getattr(principal, 'user_id', 'nobody')} graph {getattr(owner, 'user_id', 'nobody')}"


def _handler(seen: _Seen, before_reads) -> LLMHandlerMixin:
    """Real prompt preparation; *before_reads* is awaited first, so every turn is under way before any read."""

    async def endpoint(_model):
        await before_reads()
        return "http://test"

    handler = LLMHandlerMixin.__new__(LLMHandlerMixin)
    handler.knowledge_service = SimpleNamespace(conversation_aware_retrieve=seen.retrieve)
    handler._select_turn_model = MagicMock(return_value="m")
    handler._resolve_ollama_endpoint = endpoint
    handler._get_system_prompt = lambda language=None, company_id=None: f"SYSTEM for {company_id or 'no company'}"
    handler._get_compose_tool_prompt = MagicMock(return_value="")
    handler._build_conversation_context = MagicMock(return_value="")
    return handler


async def _prompts(seen: _Seen, session, contexts: list, tiered: bool) -> list:
    """``system prompt + prompt`` of one preparation per context, all running at once on one session."""
    barrier = asyncio.Barrier(len(contexts))
    handler = _handler(seen, barrier.wait)
    story = MagicMock(return_value=SimpleNamespace(generate=seen.generate))
    module = "chat_workflow.llm_handler"
    with (
        patch("chat_history.layers.TIERED_CONTEXT_ENABLED", tiered),
        patch("chat_history.layers.TieredContextBuilder.build", new=lambda _self, **kwargs: seen.build(**kwargs)),
        patch("memory.essential_story.EssentialStoryGenerator", story),
        patch("chat_workflow.tiered_context_sources.resolve_memory_graph", AsyncMock(return_value=None)),
        patch("chat_workflow.tiered_context_sources.resolve_goal_ancestry", AsyncMock(return_value=None)),
        patch(f"{module}.note_chat_turn_endpoint", AsyncMock()),
        patch(f"{module}.prompt_summary", AsyncMock(return_value="")),
        patch(f"{module}._emit_before_prompt_build", AsyncMock()),
        patch(f"{module}._emit_system_prompt_ready", AsyncMock(side_effect=lambda prompt, _session: prompt)),
        patch(f"{module}._retrieve_trajectory_block", AsyncMock(return_value="")),
        patch(f"{module}._emit_prompt_hooks", AsyncMock(side_effect=lambda prompt, *_: prompt)),
    ):
        turns = [handler._prepare_llm_request_params(session, "how do I deploy", context=c) for c in contexts]
        return [params["system_prompt"] + params["prompt"] for params in await asyncio.gather(*turns)]


def _session(**metadata) -> SimpleNamespace:
    return SimpleNamespace(session_id="shared", metadata=metadata, conversation_history=[])


def _last_stamp_is(user: str) -> SimpleNamespace:
    """A shared session as it is once *user*'s turn has stamped it: what every other turn would read back."""
    return _session(user_id=f"user-{user}", org_id=f"company-{user}", company_id=f"company-{user}")


@pytest.mark.parametrize("tiered", [False, True], ids=["default", "tiered"])
async def test_two_users_at_once_each_get_only_their_own_facts_summary_and_company(tiered):
    seen, session = _Seen(), _last_stamp_is("bob")
    alice_turn, bob_turn = _context("alice"), _context("bob")

    alice, bob = await _prompts(seen, session, [alice_turn, bob_turn], tiered)

    memory = "layers of user-{0} graph user-{0}" if tiered else "summary of user-{0}"
    for prompt, mine, theirs in ((alice, "alice", "bob"), (bob, "bob", "alice")):
        assert f"facts of user-{mine}" in prompt
        assert memory.format(mine) in prompt
        assert f"SYSTEM for company-{mine}" in prompt
        assert f"user-{theirs}" not in prompt and f"company-{theirs}" not in prompt


@pytest.mark.parametrize("tiered", [False, True], ids=["default", "tiered"])
async def test_a_turn_with_no_verified_user_never_borrows_the_sessions_identity(tiered):
    seen, session = _Seen(), _last_stamp_is("bob")

    (prompt,) = await _prompts(seen, session, [None], tiered)

    assert "user-bob" not in prompt and "company-bob" not in prompt
    assert "SYSTEM for no company" in prompt
    assert seen.knowledge == [SYSTEM_SCOPE]
    if tiered:
        assert seen.tiered == [(SYSTEM_SCOPE, None)]
    else:
        assert seen.summary == [None]
