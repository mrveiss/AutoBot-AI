# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``POST /api/nl-search/explain`` uses the shared language model client, and says when there is none (#24381)."""

from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

import api.natural_language_search as nl_search
import api.nl_code_explainer as explainer_module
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chat",
    [
        {"return_value": LLMResponse(content="", error="no provider")},
        {"return_value": LLMResponse(content="  ")},
        {"side_effect": ConnectionError("model host down")},
    ],
    ids=["error-response", "empty-answer", "call-raises"],
)
async def test_no_model_is_answered_as_such_and_not_as_an_explanation(monkeypatch, chat):
    _model(monkeypatch, **chat)

    with pytest.raises(HTTPException) as refused:
        await nl_search.explain_code_snippet(code=_CODE, file_path="a.py", line_number=3)

    assert refused.value.status_code == 503
    assert refused.value.detail == explainer_module.NO_MODEL_NOTICE


@pytest.mark.asyncio
async def test_search_results_carry_the_notice_and_the_model_is_asked_once(monkeypatch):
    service = _model(monkeypatch, side_effect=ConnectionError("model host down"))
    explainer = explainer_module.CodeExplainer()
    first = {"content": _CODE, "file_path": "a.py", "line_number": 1}
    second = dict(first, line_number=9)

    model_up = await nl_search._add_explanation_to_result(first, explainer, True)
    await nl_search._add_explanation_to_result(second, explainer, model_up)

    assert service.chat.await_count == 1
    for result in (first, second):
        assert result["explanation"] == explainer_module.NO_MODEL_NOTICE
        assert "summary" not in result and "async/await" in result["key_concepts"]
