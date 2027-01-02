# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Claim extraction uses the one language-model service, and its failure is visible (#24275)."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from services.grounded_agent import GroundedAgent

_CLAIM = {"claim_text": "latency up", "confidence": 0.9}


def _model(**chat):
    return SimpleNamespace(chat=AsyncMock(**chat))


async def _ground(model):
    """Run a grounding pass with the agent's own dependency setup; only the services behind it are replaced."""
    with (
        patch("services.grounded_agent.get_llm_service", return_value=model),
        patch("services.grounded_agent.get_async_redis_client", new=AsyncMock(return_value=None)),
    ):
        return await GroundedAgent().respond_with_grounding("latency?", "latency up")


def _reply(content, error=None):
    return SimpleNamespace(content=content, error=error, metadata={})


@pytest.mark.asyncio
async def test_claims_come_from_the_language_model_service():
    grounded = await _ground(_model(return_value=_reply(json.dumps([_CLAIM]))))

    assert [c.claim_text for c in grounded.unverified_claims] == ["latency up"]
    assert grounded.claim_extraction_failed is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chat",
    [
        {"side_effect": ConnectionError("down")},
        {"return_value": _reply("", error="provider unavailable")},
        {"return_value": _reply("not json")},
        {"return_value": _reply(json.dumps([None, 42, {"claim_text": "x", "confidence": "high"}]))},
    ],
    ids=["raises", "error_response", "unparsable", "no_usable_claim"],
)
async def test_a_failed_extraction_is_reported_in_the_answer(chat):
    answer = (await _ground(_model(**chat))).to_dict()

    assert answer["claim_extraction_failed"] is True
    assert answer["requires_human_review"] is True


@pytest.mark.asyncio
async def test_no_claims_is_not_a_failure():
    grounded = await _ground(_model(return_value=_reply("[]")))

    assert grounded.claim_extraction_failed is False
    assert grounded.unverified_claims == []
