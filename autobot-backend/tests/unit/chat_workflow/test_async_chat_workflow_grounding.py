# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Unit tests for AsyncChatWorkflow grounded generation.

Issue #10732: Inject kb_results into the LLM prompt so generation is
grounded by KB search results from _workflow_knowledge_search.

Three scenarios verified:
  (a) non-empty kb_results + grounding enabled → LLM call receives KB context
  (b) empty kb_results → prompt unchanged (no regression)
  (c) grounding disabled via config → KB context not injected
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.helpers._llm_service_double import make_llm_service_double

_MODULE = "async_chat_workflow"
_GROUNDING_MODULE = "services.knowledge.grounding"


def _make_workflow_kb_result(content: str = "AutoBot fact", source: str = "doc-1", score: float = 0.9) -> dict:
    """Return a kb_result dict in the shape produced by _execute_kb_search."""
    return {"content": content, "source": source, "score": score, "metadata": {}}


def _make_llm(content: str = "answer"):
    """An LLMService double: a method LLMService lacks (e.g. chat_completion) raises (#19649)."""
    llm = make_llm_service_double()
    llm.chat.return_value = _make_llm_response(content)
    return llm


def _make_llm_response(content: str = "answer") -> MagicMock:
    resp = MagicMock()
    resp.content = content
    resp.model = "llama3"
    resp.tokens_used = 10
    resp.processing_time = 0.1
    resp.error = None
    return resp


# ---------------------------------------------------------------------------
# _generate_llm_response with kb_results
# ---------------------------------------------------------------------------


class TestGenerateLlmResponseGrounding:
    """Tests that _generate_llm_response injects KB context into the system message."""

    @pytest.fixture()
    def workflow(self):
        from async_chat_workflow import AsyncChatWorkflow

        return AsyncChatWorkflow()

    async def test_kb_context_reaches_llm_when_results_present(self, workflow):
        """(a) Non-empty kb_results + grounding enabled → LLM receives KB context."""
        kb_results = [_make_workflow_kb_result("grounding fact")]
        mock_llm = _make_llm()

        await workflow._generate_llm_response("question", mock_llm, kb_results)

        call_messages = mock_llm.chat.call_args[0][0]
        system_msg = next(m for m in call_messages if m["role"] == "system")
        assert "[Source 1]" in system_msg["content"]
        assert "grounding fact" in system_msg["content"]

    async def test_a_retry_after_a_quarantined_attempt_keeps_the_knowledge(self, workflow):
        """#23706: scrubbing the first attempt's citations must not empty the second attempt's context."""
        kb_results = [_make_workflow_kb_result("grounding\u200b fact")]
        mock_llm = _make_llm()
        mock_llm.chat.side_effect = [TimeoutError(), _make_llm_response()]

        await workflow._generate_llm_response("question", mock_llm, kb_results)

        assert mock_llm.chat.await_count == 2
        for call in mock_llm.chat.call_args_list:
            system_msg = next(m for m in call[0][0] if m["role"] == "system")
            assert "grounding fact" in system_msg["content"]
            assert "\u200b" not in system_msg["content"]

    async def test_no_kb_context_when_results_empty(self, workflow):
        """(b) Empty kb_results → system prompt unchanged (no [Source N] blocks)."""
        mock_llm = _make_llm()

        await workflow._generate_llm_response("question", mock_llm, [])

        call_messages = mock_llm.chat.call_args[0][0]
        system_msg = next(m for m in call_messages if m["role"] == "system")
        assert "[Source" not in system_msg["content"]
        assert "KNOWLEDGE CONTEXT" not in system_msg["content"]

    async def test_no_kb_context_when_grounding_disabled(self, workflow):
        """(c) Citation instruction disabled via config → instruction omitted."""
        kb_results = [_make_workflow_kb_result("grounding fact")]
        mock_llm = _make_llm()
        mock_cfg = MagicMock()
        mock_cfg.chat_citation_instruction_enabled = False

        with patch(f"{_GROUNDING_MODULE}.config", mock_cfg):
            await workflow._generate_llm_response("question", mock_llm, kb_results)

        call_messages = mock_llm.chat.call_args[0][0]
        system_msg = next(m for m in call_messages if m["role"] == "system")
        # [Source N] labels still present; grounding *instruction* is omitted
        assert "Answer the user's question using the knowledge sources" not in system_msg["content"]
        assert "[Source 1]" in system_msg["content"]


# ---------------------------------------------------------------------------
# _workflow_llm_generate threads kb_results through to _generate_llm_response
# ---------------------------------------------------------------------------


class TestWorkflowLlmGeneratePassesKbResults:
    """Tests that _workflow_llm_generate forwards kb_results to _generate_llm_response."""

    @pytest.fixture()
    def workflow(self):
        from async_chat_workflow import AsyncChatWorkflow

        return AsyncChatWorkflow()

    async def test_kb_results_forwarded_to_generate(self, workflow):
        """kb_results passed to _workflow_llm_generate reach _generate_llm_response."""
        kb_results = [_make_workflow_kb_result("forwarded fact")]
        fake_response = _make_llm_response("ok")

        with patch.object(workflow, "_generate_llm_response", new=AsyncMock(return_value=fake_response)) as mock_gen:
            await workflow._workflow_llm_generate("q", MagicMock(), [], kb_results)

        _args, _kwargs = mock_gen.call_args
        # Third positional arg is kb_results
        assert _args[2] == kb_results

    async def test_empty_kb_results_passed_when_none(self, workflow):
        """When kb_results is None, _generate_llm_response receives an empty list."""
        fake_response = _make_llm_response("ok")

        with patch.object(workflow, "_generate_llm_response", new=AsyncMock(return_value=fake_response)) as mock_gen:
            await workflow._workflow_llm_generate("q", MagicMock(), [], None)

        _args, _kwargs = mock_gen.call_args
        assert _args[2] == []
