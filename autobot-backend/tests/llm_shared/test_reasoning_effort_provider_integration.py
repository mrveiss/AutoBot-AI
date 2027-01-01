# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Provider integration tests for reasoning effort wiring (#9017 / #9468).

Proves that:
- map_effort_to_provider_params merges correctly into outgoing provider requests
- auto/unset effort yields zero extra params (inert — no behavior change)
- AnthropicProvider expands thinking_tokens into the API-level thinking dict
- OpenAIProvider passes reasoning_effort through to the completions call
- Resolution order: per-conversation > user-default > auto
"""

import importlib.util
import pathlib
from typing import Any, Dict
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from autobot_shared.ai_lines import VERIFIED_USER_KEY
from llm_shared.models import LLMRequest
from llm_shared.providers.anthropic import AnthropicProvider
from llm_shared.providers.openai import OpenAIProvider

# ---------------------------------------------------------------------------
# Load real reasoning_effort module directly (bypasses conftest MagicMock stub)
# ---------------------------------------------------------------------------
_RE_PATH = pathlib.Path(__file__).parent.parent.parent / "llm_shared" / "providers" / "reasoning_effort.py"
_re_spec = importlib.util.spec_from_file_location("llm_shared.providers.reasoning_effort", str(_RE_PATH))
_re_mod = importlib.util.module_from_spec(_re_spec)
_re_spec.loader.exec_module(_re_mod)
map_effort_to_provider_params = _re_mod.map_effort_to_provider_params
_map_effort_to_provider_params = _re_mod._map_effort_to_provider_params
_VALID_EFFORT_LEVELS = _re_mod._VALID_EFFORT_LEVELS


# ---------------------------------------------------------------------------
# map_effort_to_provider_params — public API
# ---------------------------------------------------------------------------


class TestMapEffortToProviderParamsPublic:
    """Public wrapper validates invalid inputs → 'auto' (inert, no 500)."""

    def test_invalid_effort_becomes_auto(self):
        """Unknown effort string must not raise; returns {} (inert)."""
        result = map_effort_to_provider_params("godlike", "anthropic")
        assert result == {}

    def test_none_effort_becomes_auto(self):
        result = map_effort_to_provider_params(None, "anthropic")
        assert result == {}

    def test_valid_effort_passthrough(self):
        result = map_effort_to_provider_params("high", "anthropic")
        assert result == {"thinking_tokens": 10000}

    def test_auto_is_inert_for_all_providers(self):
        for provider in ("anthropic", "openai", "bedrock", "vertex", "gemini", "unknown"):
            assert map_effort_to_provider_params("auto", provider) == {}


# ---------------------------------------------------------------------------
# Per-provider param mapping correctness
# ---------------------------------------------------------------------------


class TestAnthropicParamMapping:
    @pytest.mark.parametrize(
        "effort,expected_tokens",
        [("low", 2000), ("medium", 5000), ("high", 10000)],
    )
    def test_thinking_tokens_by_effort(self, effort, expected_tokens):
        result = _map_effort_to_provider_params(effort, "anthropic")
        assert result == {"thinking_tokens": expected_tokens}

    def test_none_returns_empty(self):
        assert _map_effort_to_provider_params(None, "anthropic") == {}


class TestOpenAIParamMapping:
    @pytest.mark.parametrize("effort", ["low", "medium", "high"])
    def test_reasoning_effort_passthrough(self, effort):
        result = _map_effort_to_provider_params(effort, "openai")
        assert result == {"reasoning_effort": effort}

    def test_auto_returns_empty(self):
        assert _map_effort_to_provider_params("auto", "openai") == {}


class TestBedrockParamMapping:
    @pytest.mark.parametrize(
        "effort,expected_tokens",
        [("low", 2000), ("medium", 5000), ("high", 10000)],
    )
    def test_thinking_tokens_by_effort(self, effort, expected_tokens):
        result = _map_effort_to_provider_params(effort, "bedrock")
        assert result == {"thinking_tokens": expected_tokens}

    def test_auto_returns_empty(self):
        assert _map_effort_to_provider_params("auto", "bedrock") == {}


class TestVertexParamMapping:
    @pytest.mark.parametrize("effort", ["low", "medium", "high"])
    def test_gemini_returns_empty_for_all_efforts(self, effort):
        assert _map_effort_to_provider_params(effort, "vertex") == {}
        assert _map_effort_to_provider_params(effort, "gemini") == {}

    def test_auto_returns_empty(self):
        assert _map_effort_to_provider_params("auto", "vertex") == {}


# ---------------------------------------------------------------------------
# AnthropicProvider: thinking_tokens → thinking dict expansion
# ---------------------------------------------------------------------------


class TestAnthropicProviderThinkingTokensExpansion:
    """Verify _build_request_kwargs expands thinking_tokens into the
    Anthropic-native thinking dict when api_kwargs carries thinking_tokens."""

    @staticmethod
    def _sdk_kwargs(api_kwargs: Dict[str, Any]) -> Dict[str, Any]:
        request = LLMRequest(messages=[{"role": "user", "content": "hi"}], metadata={"api_kwargs": api_kwargs})
        provider = AnthropicProvider(settings={"api_key": "k"})
        # A pre-4.6 model takes a token budget; a newer one gets the adaptive form (#20884).
        kwargs, _headers, _ = provider._build_request_kwargs("claude-sonnet-4-20250514", request)
        return kwargs

    def test_thinking_tokens_expands_to_thinking_dict(self):
        """thinking_tokens in api_kwargs → thinking dict, and room for the answer."""
        kwargs = self._sdk_kwargs({"thinking_tokens": 5000})

        assert kwargs["thinking"] == {"type": "enabled", "budget_tokens": 5000}
        # max(5000 + 1000, 8192) = 8192 — the 8192 floor applies when the caller names no max_tokens
        assert kwargs["max_tokens"] == 8192
        assert "thinking_tokens" not in kwargs

    def test_existing_thinking_dict_not_overwritten(self):
        """If 'thinking' already set, thinking_tokens expansion is skipped."""
        given = {"type": "enabled", "budget_tokens": 9999}

        kwargs = self._sdk_kwargs({"thinking_tokens": 2000, "thinking": dict(given)})

        assert kwargs["thinking"] == given

    def test_auto_effort_yields_no_thinking_tokens(self):
        """auto effort → empty api_kwargs → no thinking expansion."""
        params = map_effort_to_provider_params("auto", "anthropic")
        assert params == {}
        # No thinking_tokens → expansion code never runs
        thinking_tokens = params.pop("thinking_tokens", None)
        assert thinking_tokens is None

    @pytest.mark.parametrize(
        "effort,expected_budget",
        [("low", 2000), ("medium", 5000), ("high", 10000)],
    )
    def test_all_effort_levels_produce_correct_budget(self, effort, expected_budget):
        params = map_effort_to_provider_params(effort, "anthropic")
        assert params.get("thinking_tokens") == expected_budget


# ---------------------------------------------------------------------------
# OpenAIProvider: reasoning_effort in api_kwargs → params dict
# ---------------------------------------------------------------------------


class TestOpenAIProviderReasoningEffortMerge:
    """Verify that api_kwargs["reasoning_effort"] is merged into OpenAI params."""

    @staticmethod
    def _effort_params(api_kwargs: Dict[str, Any]) -> Dict[str, Any]:
        request = LLMRequest(messages=[], metadata={"api_kwargs": api_kwargs})
        return OpenAIProvider(settings={"api_key": "k"})._extra_params(request)

    @pytest.mark.parametrize("effort", ["low", "medium", "high"])
    def test_reasoning_effort_merged_into_params(self, effort):
        api_kwargs = {"reasoning_effort": effort}
        assert self._effort_params(api_kwargs) == {"reasoning_effort": effort}

    def test_auto_effort_not_merged(self):
        api_kwargs = {"reasoning_effort": "auto"}
        assert self._effort_params(api_kwargs) == {}

    def test_missing_effort_not_merged(self):
        api_kwargs: Dict[str, Any] = {}
        assert self._effort_params(api_kwargs) == {}

    def test_invalid_effort_not_merged(self):
        """Invalid effort clamps to auto → no merge."""
        api_kwargs = {"reasoning_effort": "godlike"}
        assert self._effort_params(api_kwargs) == {}


# ---------------------------------------------------------------------------
# Resolution order: per-conversation > user-default > auto
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resolution_order_per_conversation_wins():
    """Per-conversation effort overrides user default."""
    from chat_workflow.reasoning_kwargs import resolve_reasoning_effort as _resolve_reasoning_effort

    context = {"reasoning_effort": "high", VERIFIED_USER_KEY: "u-1"}
    mock_prefs = MagicMock()
    mock_prefs.reasoning_effort = "low"

    with patch("api.users._get_user_preferences_from_redis", return_value=mock_prefs):
        effort = await _resolve_reasoning_effort(context)

    assert effort == "high"


@pytest.mark.asyncio
async def test_resolution_order_user_default_used_when_no_per_conversation():
    """User-default used when no per-conversation value in context."""
    from chat_workflow.reasoning_kwargs import resolve_reasoning_effort as _resolve_reasoning_effort

    context = {VERIFIED_USER_KEY: "u-2"}
    mock_prefs = MagicMock()
    mock_prefs.reasoning_effort = "medium"

    with patch("api.users._get_user_preferences_from_redis", new=AsyncMock(return_value=mock_prefs)):
        effort = await _resolve_reasoning_effort(context)

    assert effort == "medium"


@pytest.mark.asyncio
async def test_resolution_order_falls_back_to_auto_when_no_user():
    """No context effort + no verified user → 'auto' (inert)."""
    from chat_workflow.reasoning_kwargs import resolve_reasoning_effort as _resolve_reasoning_effort

    context: Dict[str, Any] = {}
    effort = await _resolve_reasoning_effort(context)
    assert effort == "auto"


@pytest.mark.asyncio
async def test_resolution_order_redis_error_falls_back_to_auto():
    """Redis error during user-default lookup → 'auto' (safe fallback)."""
    from redis.exceptions import RedisError

    from chat_workflow.reasoning_kwargs import resolve_reasoning_effort as _resolve_reasoning_effort

    context = {VERIFIED_USER_KEY: "u-3"}

    with patch("api.users._get_user_preferences_from_redis", new=AsyncMock(side_effect=RedisError("conn refused"))):
        effort = await _resolve_reasoning_effort(context)

    assert effort == "auto"


@pytest.mark.asyncio
async def test_chat_endpoint_resolution_per_message_wins():
    """_resolve_chat_reasoning_effort: per-message field wins over user default."""
    from api.chat import _resolve_chat_reasoning_effort
    from api.schemas_chat import ChatMessage

    msg = ChatMessage(content="hello", session_id="s-1", reasoning_effort="low")
    mock_prefs = MagicMock()
    mock_prefs.reasoning_effort = "high"

    with patch("api.users._get_user_preferences_from_redis", new=AsyncMock(return_value=mock_prefs)):
        effort = await _resolve_chat_reasoning_effort(msg, "u-1")

    assert effort == "low"


@pytest.mark.asyncio
async def test_chat_endpoint_resolution_user_default_when_no_per_message():
    """_resolve_chat_reasoning_effort: user-default used when message has no effort."""
    from api.chat import _resolve_chat_reasoning_effort
    from api.schemas_chat import ChatMessage

    msg = ChatMessage(content="hello", session_id="s-1")
    mock_prefs = MagicMock()
    mock_prefs.reasoning_effort = "medium"

    with patch("api.users._get_user_preferences_from_redis", new=AsyncMock(return_value=mock_prefs)):
        effort = await _resolve_chat_reasoning_effort(msg, "u-1")

    assert effort == "medium"


@pytest.mark.asyncio
async def test_chat_endpoint_resolution_auto_explicit_is_inert():
    """Explicit 'auto' on message is treated as inert (user-default may still apply)."""
    from api.chat import _resolve_chat_reasoning_effort
    from api.schemas_chat import ChatMessage

    msg = ChatMessage(content="hello", session_id="s-1", reasoning_effort="auto")
    mock_prefs = MagicMock()
    mock_prefs.reasoning_effort = "high"

    with patch("api.users._get_user_preferences_from_redis", new=AsyncMock(return_value=mock_prefs)):
        effort = await _resolve_chat_reasoning_effort(msg, "u-1")

    # 'auto' on message → fall through to user default
    assert effort == "high"


# ---------------------------------------------------------------------------
# Inert-by-default: auto/unset yields no behavior change
# ---------------------------------------------------------------------------


class TestInertByDefault:
    """Confirm that auto/None/unset effort produces empty param dicts across all providers."""

    @pytest.mark.parametrize("provider", ["anthropic", "openai", "bedrock", "vertex", "gemini", "custom"])
    def test_auto_produces_no_params(self, provider):
        assert map_effort_to_provider_params("auto", provider) == {}

    @pytest.mark.parametrize("provider", ["anthropic", "openai", "bedrock", "vertex", "gemini", "custom"])
    def test_none_produces_no_params(self, provider):
        assert map_effort_to_provider_params(None, provider) == {}

    @pytest.mark.parametrize("provider", ["anthropic", "openai", "bedrock"])
    def test_empty_string_produces_no_params(self, provider):
        # empty string is treated as None → auto
        assert map_effort_to_provider_params("", provider) == {}
