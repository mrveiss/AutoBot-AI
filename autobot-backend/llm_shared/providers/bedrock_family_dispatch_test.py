# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Bedrock dispatches on the model family, not on a geo or global profile prefix (#22896)."""

from __future__ import annotations

import json
import re
from unittest.mock import MagicMock

import pytest

from autobot_shared.ssot_claude_models import CLAUDE_BEDROCK_IDS, CLAUDE_FABLE
from llm_shared.models import LLMRequest
from llm_shared.providers.bedrock import BedrockProvider

_REQUEST = LLMRequest(messages=[{"role": "user", "content": "hi"}], model_name="x")
_FAMILY_IDS = [
    CLAUDE_BEDROCK_IDS[CLAUDE_FABLE],
    "us.anthropic.claude-sonnet-5-5",
    "eu.anthropic.claude-sonnet-5-5",
    "apac.anthropic.claude-sonnet-5-5",
    "anthropic.claude-sonnet-5-5",
]


@pytest.mark.parametrize("model_id", _FAMILY_IDS)
def test_a_claude_id_builds_the_claude_body_whatever_its_profile_prefix(model_id):
    body = BedrockProvider(settings={})._build_request_body(model_id, _REQUEST)

    assert body["anthropic_version"] == "bedrock-2023-05-31"


def test_a_prefixed_nova_id_builds_the_nova_body():
    body = BedrockProvider(settings={})._build_request_body("us.amazon.nova-lite-v1:0", _REQUEST)

    assert "inferenceConfig" in body


def test_an_unknown_family_is_still_rejected_with_its_prefix_intact():
    with pytest.raises(ValueError, match=re.escape("us.unknown.model")):
        BedrockProvider(settings={})._build_request_body("us.unknown.model", _REQUEST)


@pytest.mark.parametrize("model_id", _FAMILY_IDS)
def test_a_claude_profile_response_is_parsed_as_claude(model_id):
    body = {"content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 1, "output_tokens": 1}}

    response = BedrockProvider(settings={})._parse_response(model_id, body, 0.0)

    assert response.content == "ok"


async def test_a_claude_profile_stream_yields_its_text_deltas(monkeypatch):
    chunk = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "hello"}}
    client = MagicMock()
    client.invoke_model_with_response_stream.return_value = {"body": [{"chunk": {"bytes": json.dumps(chunk).encode()}}]}
    provider = BedrockProvider(settings={})
    monkeypatch.setattr(provider, "_ensure_runtime_client", lambda *a, **k: client)
    request = LLMRequest(messages=[{"role": "user", "content": "hi"}], model_name=CLAUDE_BEDROCK_IDS[CLAUDE_FABLE])

    assert [t async for t in provider.stream_completion(request)] == ["hello"]
