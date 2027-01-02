# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``POST /api/nl-search/explain`` uses the shared language model client, and says when there is none (#24381)."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

import api.natural_language_search as nl_search
import api.nl_code_explainer as explainer_module
from api.schemas_knowledge import NLSearchRequest
from autobot_shared.ssot_constants import QueryDefaults
from llm_shared.models import LLMResponse
from llm_shared.types import LLMType

_CODE = "async def fetch():\n    return await get()"
_ANSWER = "SUMMARY: Fetches\nEXPLANATION: It awaits get.\nPURPOSE: Read\nCONCEPTS: async, await"


def _model(monkeypatch, **chat):
    service = AsyncMock()
    service.chat = AsyncMock(**chat)
    monkeypatch.setattr(explainer_module, "get_llm_service", lambda: service)
    return service


@pytest.mark.asyncio
async def test_the_explanation_comes_from_the_shared_llm_service(monkeypatch):
    service = _model(monkeypatch, return_value=LLMResponse(content=_ANSWER))

    answer = await nl_search.explain_code_snippet(code=_CODE, file_path="a.py", line_number=3)

    assert answer["summary"] == "Fetches" and answer["detailed_explanation"] == "It awaits get."
    assert service.chat.await_args.kwargs["llm_type"] == LLMType.TASK


def _error(text):
    return {"return_value": LLMResponse(content="", error=text, provider="openai")}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chat", "notice"),
    [
        ({"return_value": LLMResponse(content="", error="no", provider="none")}, explainer_module.NO_MODEL_NOTICE),
        ({"side_effect": ConnectionError("model host down")}, explainer_module.NO_MODEL_NOTICE),
        ({"return_value": LLMResponse(content="", error="content policy")}, explainer_module.NO_ANSWER_NOTICE),
        ({"return_value": LLMResponse(content="  ")}, explainer_module.NO_ANSWER_NOTICE),
        ({"return_value": LLMResponse(content="This code fetches.")}, explainer_module.NO_ANSWER_NOTICE),
        (_error("openai circuit breaker open"), explainer_module.NO_MODEL_NOTICE),
        (_error("HTTP 401 Unauthorized"), explainer_module.NO_MODEL_NOTICE),
        (_error("You exceeded your current quota"), explainer_module.NO_MODEL_NOTICE),
        (_error("All fallback models exhausted (2 attempts)"), explainer_module.NO_MODEL_NOTICE),
    ],
    ids=[
        "no-provider",
        "connection-fails",
        "refused",
        "empty-answer",
        "another-form",
        "breaker-open",
        "bad-key",
        "quota-spent",
        "chain-exhausted",
    ],
)
async def test_no_explanation_is_answered_as_such(monkeypatch, chat, notice):
    _model(monkeypatch, **chat)

    with pytest.raises(HTTPException) as refused:
        await nl_search.explain_code_snippet(code=_CODE, file_path="a.py", line_number=3)

    assert refused.value.status_code == 503
    assert refused.value.detail == notice


def _results(count):
    return [{"content": _CODE, "file_path": "a.py", "line_number": n} for n in range(count)]


@pytest.mark.asyncio
async def test_only_the_first_results_are_sent_and_the_rest_say_so(monkeypatch):
    service = _model(monkeypatch, return_value=LLMResponse(content=_ANSWER))
    results = _results(explainer_module.EXPLAIN_LIMIT + 2)

    await explainer_module.explain_results(results, explainer_module.CodeExplainer())

    assert service.chat.await_count == explainer_module.EXPLAIN_LIMIT
    assert results[0]["summary"] == "Fetches"
    assert results[-1]["explanation"] == explainer_module.NOT_EXPLAINED_NOTICE


@pytest.mark.asyncio
async def test_an_unreachable_model_is_asked_once(monkeypatch):
    service = _model(monkeypatch, side_effect=ConnectionError("model host down"))
    results = _results(explainer_module.EXPLAIN_LIMIT + 1)

    await explainer_module.explain_results(results, explainer_module.CodeExplainer())

    assert service.chat.await_count == 1
    asked, beyond = results[:-1], results[-1]
    assert {r["explanation"] for r in asked} == {explainer_module.NO_MODEL_NOTICE}
    assert beyond["explanation"] == explainer_module.NOT_EXPLAINED_NOTICE
    assert "async/await" in beyond["key_concepts"]


@pytest.mark.asyncio
async def test_one_refused_snippet_does_not_stop_the_others(monkeypatch):
    refusal = LLMResponse(content="", error="content policy")
    _model(monkeypatch, side_effect=[refusal, LLMResponse(content=_ANSWER)])
    results = _results(2)

    await explainer_module.explain_results(results, explainer_module.CodeExplainer())

    assert results[0]["explanation"] == explainer_module.NO_ANSWER_NOTICE
    assert results[1]["explanation"] == "It awaits get."


@pytest.mark.asyncio
async def test_the_results_come_back_when_the_time_budget_is_used_up(monkeypatch):
    async def _never(*_args, **_kwargs):
        await asyncio.Event().wait()

    _model(monkeypatch, side_effect=_never)
    monkeypatch.setattr(explainer_module, "EXPLAIN_BUDGET_SECONDS", 0.01)
    results = _results(explainer_module.EXPLAIN_LIMIT + 1)

    await asyncio.wait_for(explainer_module.explain_results(results, explainer_module.CodeExplainer()), 5)

    assert {r["explanation"] for r in results[:-1]} == {explainer_module.TIMED_OUT_NOTICE}
    assert results[-1]["explanation"] == explainer_module.NOT_EXPLAINED_NOTICE


def test_a_search_request_is_bounded_and_asks_for_no_explanation_unless_told():
    assert NLSearchRequest(query="where is auth").include_explanations is False
    with pytest.raises(ValidationError):
        NLSearchRequest(query="where is auth", max_results=QueryDefaults.MAX_SEARCH_LIMIT + 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["openai circuit breaker open", "HTTP 401 Unauthorized"])
async def test_an_open_breaker_or_a_bad_key_is_asked_once_and_reported_unavailable(monkeypatch, error):
    service = _model(monkeypatch, **_error(error))
    explainer = explainer_module.CodeExplainer()
    results = _results(2)

    await explainer_module.explain_results(results, explainer)

    assert service.chat.await_count == 1 and explainer.llm_available is False
    assert {r["explanation"] for r in results} == {explainer_module.NO_MODEL_NOTICE}
