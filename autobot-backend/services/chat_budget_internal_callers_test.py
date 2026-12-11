# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Internal LLM callers under the chat budget gate (#20586).

Each caller either runs under the person it works for or says why it has none, and shows a
budget refusal as such: a 402 (research) or a task result carrying the refusal (task handler),
never an empty answer or a generic failure.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import services.chat_budget_gate as gate
from llm_shared.models import LLMResponse
from llm_shared.run_credentials import get_llm_principal
from models.task_context import TaskExecutionContext
from services.research.extractor import extract_claims
from services.research.models import StoredFact
from services.research.planner import decompose_question
from services.research.synthesizer import synthesize_answer
from task_handlers.llm_handlers import LLMChatCompletionHandler

REFUSAL_TEXT = "Your hour spending limit for this user ($1.00) has been reached."


def _refusal() -> LLMResponse:
    return LLMResponse(
        content="",
        model="",
        provider="budget",
        request_id="r1",
        error=REFUSAL_TEXT,
        metadata={
            "error_code": gate.CHAT_BUDGET_ERROR_CODE,
            "i18n_key": gate.CHAT_BUDGET_I18N_KEY,
            "i18n_params": {"limit": "1.00"},
            "i18n_param_keys": {"scope": "chat.errors.budgetScope.user", "period": "chat.errors.budgetPeriod.hour"},
        },
    )


def _llm_returning(response: LLMResponse) -> MagicMock:
    return MagicMock(chat=AsyncMock(return_value=response))


def _fact() -> StoredFact:
    """A real fact: ``MagicMock(spec=StoredFact)`` has no ``content`` (a dataclass field), so the prompt build raised."""
    return StoredFact("f1", "the sky is blue", 0.9, "https://example.org", "doc-1", True)


def _assert_budget_402(exc: HTTPException) -> None:
    assert exc.status_code == 402
    assert exc.detail["error_code"] == gate.CHAT_BUDGET_ERROR_CODE
    assert exc.detail["message"] == REFUSAL_TEXT
    assert exc.detail["i18n_key"] == gate.CHAT_BUDGET_I18N_KEY


class TestResearchSteps:
    @pytest.mark.asyncio
    async def test_planner_raises_the_budget_402_not_a_fallback_plan(self):
        with pytest.raises(HTTPException) as refused:
            await decompose_question(_llm_returning(_refusal()), "what is the hourly limit")
        _assert_budget_402(refused.value)

    @pytest.mark.asyncio
    async def test_extractor_raises_the_budget_402_not_an_empty_claim_list(self):
        with pytest.raises(HTTPException) as refused:
            await extract_claims(_llm_returning(_refusal()), "page text", "https://example.org", "doc-1", 1000)
        _assert_budget_402(refused.value)

    @pytest.mark.asyncio
    async def test_synthesizer_raises_the_budget_402_not_synthesis_failed(self):
        llm = _llm_returning(_refusal())
        with pytest.raises(HTTPException) as refused:
            await synthesize_answer(llm, "q?", [_fact()])
        llm.chat.assert_awaited_once()  # the 402 comes from the refusal response, not from a failure before the call
        _assert_budget_402(refused.value)

    @pytest.mark.asyncio
    async def test_an_ordinary_llm_error_still_degrades_as_before(self):
        failed = LLMResponse(content="", model="m", provider="p", request_id="r", error="boom")
        subs = await decompose_question(_llm_returning(failed), "what is the hourly limit")
        assert [s.text for s in subs] == ["what is the hourly limit"]

    @pytest.mark.asyncio
    async def test_an_ordinary_llm_error_still_degrades_the_extractor_to_no_claims(self):
        failed = LLMResponse(content="", model="m", provider="p", request_id="r", error="boom")
        claims = await extract_claims(_llm_returning(failed), "page text", "https://example.org", "doc-1", 1000)
        assert claims == []

    @pytest.mark.asyncio
    async def test_an_ordinary_llm_error_still_degrades_the_synthesizer_to_its_notice(self):
        failed = LLMResponse(content="", model="m", provider="p", request_id="r", error="boom")
        result = await synthesize_answer(_llm_returning(failed), "q?", [_fact()])
        assert result.answer.startswith("Synthesis failed") and result.confidence == 0.0


class TestResearchRoute:
    def _client(self, orchestrator) -> TestClient:
        from auth_middleware import get_current_user
        from services.research.routes import router

        app = FastAPI()
        app.include_router(router, prefix="/research")
        app.dependency_overrides[get_current_user] = lambda: {
            "user_id": "alice",
            "username": "alice",
            "org_id": "acme",
            "role": "user",
        }
        app.state.research_orchestrator = orchestrator
        return TestClient(app)

    def test_the_research_pass_runs_as_the_caller(self):
        seen = {}

        async def research(*_a, **_k):
            seen["principal"] = get_llm_principal()
            raise HTTPException(status_code=402, detail={"error_code": gate.CHAT_BUDGET_ERROR_CODE})

        self._client(SimpleNamespace(research=research)).post("/research", json={"question": "why is it so"})
        assert seen["principal"] == ("alice", "acme")

    def test_a_spent_budget_is_a_402_not_research_request_failed(self):
        orchestrator = SimpleNamespace(
            research=AsyncMock(side_effect=HTTPException(status_code=402, detail={"error_code": "x"}))
        )
        response = self._client(orchestrator).post("/research", json={"question": "why is it so"})
        assert response.status_code == 402
        assert response.json()["detail"] == {"error_code": "x"}


class TestTaskHandler:
    def _ctx(self, response: LLMResponse, metadata: dict) -> TaskExecutionContext:
        seen = {}

        async def chat(*_a, **_k):
            seen["principal"] = get_llm_principal()
            return response

        worker = MagicMock()
        worker.llm_service.chat = chat
        ctx = TaskExecutionContext(
            worker=worker,
            task_payload={"model_name": "m", "messages": [{"role": "user", "content": "hi"}]},
            user_role="user",
            task_id="t1",
            metadata=metadata,
        )
        ctx.audit_log = MagicMock()
        ctx.seen = seen
        return ctx

    @pytest.mark.asyncio
    async def test_the_call_runs_as_the_task_submitter(self):
        ctx = self._ctx(_refusal(), {"user_id": "alice", "org_id": "acme"})
        await LLMChatCompletionHandler().execute(ctx)
        assert ctx.seen["principal"] == ("alice", "acme")

    @pytest.mark.asyncio
    async def test_a_system_origin_task_has_no_principal(self):
        ctx = self._ctx(LLMResponse(content="ok", model="m", provider="p", request_id="r"), {})
        await LLMChatCompletionHandler().execute(ctx)
        assert ctx.seen["principal"] is None

    @pytest.mark.asyncio
    async def test_a_budget_refusal_is_reported_as_one_not_as_a_failed_completion(self):
        ctx = self._ctx(_refusal(), {"user_id": "alice", "org_id": "acme"})
        result = await LLMChatCompletionHandler().execute(ctx)
        assert result["status"] == "error"
        assert result["message"] == REFUSAL_TEXT
        assert result["error_code"] == gate.CHAT_BUDGET_ERROR_CODE
        assert result["i18n_key"] == gate.CHAT_BUDGET_I18N_KEY
        assert ctx.audit_log.call_args.args[2]["reason"] == "budget_exhausted"
