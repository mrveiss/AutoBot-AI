# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""OpenAI output-token-limit field depends on the model family (#22263).

o-series reasoning models reject ``max_tokens`` and require
``max_completion_tokens``. Both the primary request and a failover hop to a
backup model are built by ``_build_params`` (non-streaming and streaming share
it), so asserting at that boundary covers every route.
"""

from __future__ import annotations

import pytest

from autobot_shared.ssot_constants import (
    OPENAI_O1,
    OPENAI_O1_MINI,
    OPENAI_O1_PREVIEW,
    OPENAI_O3,
    OPENAI_O3_MINI,
    OPENAI_O4_MINI,
)
from llm_shared.model_fallback_coordinator import ModelFallbackCoordinator
from llm_shared.model_param_registry import is_reasoning_model
from llm_shared.models import LLMRequest
from llm_shared.providers.groq import GroqProvider
from llm_shared.providers.openai import _OPENAI_MODELS, OpenAIProvider

_MESSAGES = [{"role": "user", "content": "hi"}]


def _params(model: str, *, backup: bool = False) -> dict:
    """Build params for *model* as a primary request or as a real failover hop.

    The failover path clones the request with ``_clone_with_model`` and the
    provider then reads ``request.model_name`` (``_chat_completion_impl``).
    """
    request = LLMRequest(messages=_MESSAGES, max_tokens=256, model_name="gpt-4o" if backup else model)
    provider = OpenAIProvider(settings={"api_key": "k"})
    if backup:
        request = ModelFallbackCoordinator._clone_with_model(request, model, "openai")
        assert request.model_name == model
    return provider._build_params(request, request.model_name or provider._default_model_name())


@pytest.mark.parametrize("model", ["o1", "o1-preview", "o1-mini", "o3", "o3-mini", "o4-mini", "o3-2025-04-16"])
@pytest.mark.parametrize("backup", [False, True])
def test_reasoning_model_gets_max_completion_tokens(model, backup):
    params = _params(model, backup=backup)

    assert params["max_completion_tokens"] == 256
    assert "max_tokens" not in params


@pytest.mark.parametrize("model", ["gpt-4o", "gpt-4o-mini", "gpt-4-turbo"])
@pytest.mark.parametrize("backup", [False, True])
def test_chat_model_gets_max_tokens(model, backup):
    params = _params(model, backup=backup)

    assert params["max_tokens"] == 256
    assert "max_completion_tokens" not in params


def test_predicate_is_the_registry_one():
    assert is_reasoning_model("o1") is True
    assert is_reasoning_model("gpt-4o") is False
    assert is_reasoning_model("") is False


def test_other_openai_compatible_providers_keep_max_tokens():
    request = LLMRequest(messages=_MESSAGES, max_tokens=256, model_name="o1")

    params = GroqProvider(settings={"api_key": "k"})._build_params(request, "o1")

    assert params["max_tokens"] == 256


@pytest.mark.parametrize("model", ["o1", "o3-mini", "o4-mini", "o3-2025-04-16"])
@pytest.mark.parametrize("backup", [False, True])
def test_reasoning_model_gets_no_temperature(model, backup):
    """#22428: the registry predicate that picks the token field also drops temperature."""
    assert "temperature" not in _params(model, backup=backup)


@pytest.mark.parametrize("model", ["gpt-4o", "gpt-4o-mini", "gpt-4-turbo"])
@pytest.mark.parametrize("backup", [False, True])
def test_chat_model_keeps_temperature(model, backup):
    assert "temperature" in _params(model, backup=backup)


def test_other_openai_compatible_providers_keep_temperature():
    request = LLMRequest(messages=_MESSAGES, max_tokens=256, model_name="o1")

    params = GroqProvider(settings={"api_key": "k"})._build_params(request, "o1")

    assert "temperature" in params


@pytest.mark.parametrize(
    "model",
    [OPENAI_O1, OPENAI_O1_MINI, OPENAI_O1_PREVIEW, OPENAI_O3, OPENAI_O3_MINI, OPENAI_O4_MINI],
)
def test_every_advertised_o_series_name_is_a_reasoning_model(model):
    assert is_reasoning_model(model) is True


def test_provider_advertised_o_series_models_are_reasoning_models():
    advertised = [m for m in _OPENAI_MODELS if m.startswith("o")]
    assert advertised
    assert all(is_reasoning_model(m) for m in advertised)


@pytest.mark.parametrize("model", ["omni-x", "openai/o3", "o3-mini-high", "gpt-4o"])
def test_non_reasoning_and_prefixed_names_are_not_reasoning_models(model):
    assert is_reasoning_model(model) is False
