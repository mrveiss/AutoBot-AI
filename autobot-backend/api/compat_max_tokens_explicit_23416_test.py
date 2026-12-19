# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23416: a compat client's own max_tokens is marked explicit, so it reaches Ollama as num_predict.

A value the client never sent (OpenAI's None, Anthropic's model-level 1024 fallback) is not a cap to send.
"""

import pytest

from api import anthropic_compat, openai_compat
from api.schemas_code import ChatCompletionRequest

_MESSAGES = [{"role": "user", "content": "hi"}]


@pytest.mark.parametrize("body, explicit", [({}, False), ({"max_tokens": 300}, True)], ids=["unset", "sent"])
def test_openai_compat_marks_only_a_sent_max_tokens(body, explicit):
    request = openai_compat._build_llm_request(ChatCompletionRequest(messages=_MESSAGES, **body))
    assert request.max_tokens_explicit is explicit


@pytest.mark.parametrize("body, explicit", [({}, False), ({"max_tokens": 300}, True)], ids=["default", "sent"])
def test_anthropic_compat_marks_only_a_sent_max_tokens(body, explicit):
    request = anthropic_compat._build_llm_request(anthropic_compat.AnthropicRequest(messages=_MESSAGES, **body))
    assert request.max_tokens_explicit is explicit
    assert request.max_tokens == body.get("max_tokens", 1024)
