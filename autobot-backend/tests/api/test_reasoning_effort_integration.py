# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Integration tests for reasoning effort backend (MVA-3028).

Covers:
- UserPreferences model validation
- GET/PATCH /users/me/preferences via endpoint functions
- _map_effort_to_provider_params correctness under real import paths
- /chat endpoint passes thinking_mode_enabled / thinking_budget_tokens through
  to the LLM context
"""

# Load the real reasoning_effort module directly to bypass the llm_shared stub
# registered in conftest.py, which replaces llm_shared.providers with a MagicMock.
import importlib.util as _ilu
import pathlib as _pathlib
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.exceptions import RedisError

from api.chat import router as chat_router
from api.users import (
    UserPreferences,
    _get_user_preferences_from_redis,
    _store_user_preferences_to_redis,
)
from config.manager import ConfigManager

_re_spec = _ilu.spec_from_file_location(
    "llm_shared.providers.reasoning_effort",
    str(_pathlib.Path(__file__).parent.parent.parent / "llm_shared" / "providers" / "reasoning_effort.py"),
)
_re_mod = _ilu.module_from_spec(_re_spec)
_re_spec.loader.exec_module(_re_mod)
_map_effort_to_provider_params = _re_mod._map_effort_to_provider_params


@pytest.fixture(autouse=True)
def _own_chat(monkeypatch):
    """The routes' ownership check (#24482) is not what these tests drive."""
    monkeypatch.setattr("api.chat.validate_chat_ownership", AsyncMock(return_value={}))


# ---------------------------------------------------------------------------
# UserPreferences model validation
# ---------------------------------------------------------------------------


class TestUserPreferencesModel:
    @pytest.mark.parametrize("effort", ["low", "medium", "high", "auto"])
    def test_valid_effort_accepted(self, effort):
        pref = UserPreferences(reasoning_effort=effort)
        assert pref.reasoning_effort == effort

    def test_default_is_auto(self):
        pref = UserPreferences()
        assert pref.reasoning_effort == "auto"

    def test_invalid_effort_rejected(self):
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            UserPreferences(reasoning_effort="extreme")

    def test_empty_effort_rejected(self):
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            UserPreferences(reasoning_effort="")


# ---------------------------------------------------------------------------
# Redis helpers
# ---------------------------------------------------------------------------


def _async_redis(mock_redis):
    """Return an AsyncMock that, when awaited, yields mock_redis."""
    return AsyncMock(return_value=mock_redis)


def _redis_get_only(field: str, value: bytes):
    """Return an async get() that yields value only for the given preference field."""

    async def _get(key):
        return value if key.endswith(f":{field}") else None

    return _get


@pytest.mark.asyncio
async def test_get_preferences_returns_stored_value():
    mock_redis = AsyncMock()
    mock_redis.get.side_effect = _redis_get_only("reasoning_effort", b"high")
    with patch("api.users.get_async_redis_client", new=_async_redis(mock_redis)):
        pref = await _get_user_preferences_from_redis("user-123")
    assert pref.reasoning_effort == "high"


@pytest.mark.asyncio
async def test_get_preferences_defaults_to_auto_when_missing():
    mock_redis = AsyncMock()
    mock_redis.get.return_value = None
    with patch("api.users.get_async_redis_client", new=_async_redis(mock_redis)):
        pref = await _get_user_preferences_from_redis("user-456")
    assert pref.reasoning_effort == "auto"


@pytest.mark.asyncio
async def test_get_preferences_returns_auto_on_redis_error():
    mock_redis = AsyncMock()
    mock_redis.get.side_effect = RedisError("connection refused")
    with patch("api.users.get_async_redis_client", new=_async_redis(mock_redis)):
        pref = await _get_user_preferences_from_redis("user-789")
    assert pref.reasoning_effort == "auto"


@pytest.mark.asyncio
async def test_store_preferences_calls_redis_set():
    mock_redis = AsyncMock()
    with patch("api.users.get_async_redis_client", new=_async_redis(mock_redis)):
        await _store_user_preferences_to_redis("user-123", UserPreferences(reasoning_effort="medium"))
    mock_redis.set.assert_any_await("user:user-123:preferences:reasoning_effort", "medium")


# ---------------------------------------------------------------------------
# Endpoint internals: GET /users/me/preferences
# The route handlers are wrapped by @with_error_handling without parentheses,
# which means the inner async function is best tested via its module-level
# private helpers rather than through the decorated route object.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_preferences_full_flow_returns_correct_effort():
    """Full get-preferences flow: Redis returns stored value → correct pref returned."""
    mock_redis = AsyncMock()
    mock_redis.get.side_effect = _redis_get_only("reasoning_effort", b"low")
    with patch("api.users.get_async_redis_client", new=_async_redis(mock_redis)):
        pref = await _get_user_preferences_from_redis("u-abc")
    assert pref.reasoning_effort == "low"


@pytest.mark.asyncio
async def test_update_preferences_full_flow_stores_effort():
    """Full update-preferences flow: stores correct value in Redis."""
    mock_redis = AsyncMock()
    with patch("api.users.get_async_redis_client", new=_async_redis(mock_redis)):
        await _store_user_preferences_to_redis("u-xyz", UserPreferences(reasoning_effort="high"))
    mock_redis.set.assert_any_await("user:u-xyz:preferences:reasoning_effort", "high")


# ---------------------------------------------------------------------------
# Appearance preferences (#8988): theme/accent/density persist per account
# ---------------------------------------------------------------------------


class TestAppearancePreferencesModel:
    def test_appearance_defaults(self):
        pref = UserPreferences()
        assert pref.theme == "light"
        assert pref.accent_color == "theme"
        assert pref.layout_density == "comfortable"
        assert pref.font_size == "medium"
        assert pref.theme_preset == "auto"

    @pytest.mark.parametrize("theme", ["light", "dark", "contrast", "mono", "system"])
    def test_valid_theme_accepted(self, theme):
        assert UserPreferences(theme=theme).theme == theme

    def test_invalid_theme_rejected(self):
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            UserPreferences(theme="neon")

    def test_the_theme_accent_is_accepted(self):
        # #18223: `theme` is the accent that sets none; a client sending it must not get a 422.
        assert UserPreferences(accent_color="theme").accent_color == "theme"

    def test_invalid_accent_rejected(self):
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            UserPreferences(accent_color="chartreuse")

    def test_invalid_density_rejected(self):
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            UserPreferences(layout_density="cramped")


@pytest.mark.asyncio
async def test_store_appearance_writes_all_fields():
    """Storing appearance prefs writes a Redis key per field."""
    mock_redis = AsyncMock()
    prefs = UserPreferences(
        reasoning_effort="low",
        theme="light",
        accent_color="purple",
        layout_density="compact",
        font_size="large",
        theme_preset="catppuccin-latte",
    )
    with patch("api.users.get_async_redis_client", new=_async_redis(mock_redis)):
        await _store_user_preferences_to_redis("u-app", prefs)
    mock_redis.set.assert_any_await("user:u-app:preferences:theme", "light")
    mock_redis.set.assert_any_await("user:u-app:preferences:accent_color", "purple")
    mock_redis.set.assert_any_await("user:u-app:preferences:layout_density", "compact")
    mock_redis.set.assert_any_await("user:u-app:preferences:font_size", "large")
    mock_redis.set.assert_any_await("user:u-app:preferences:theme_preset", "catppuccin-latte")


@pytest.mark.asyncio
async def test_appearance_round_trip_returns_stored_values():
    """Save → load returns the stored appearance prefs (cross-device round-trip)."""
    store: dict[str, str] = {}

    async def _set(key, value):
        store[key] = value

    async def _get(key):
        return store.get(key)

    mock_redis = AsyncMock()
    mock_redis.set.side_effect = _set
    mock_redis.get.side_effect = _get

    saved = UserPreferences(
        theme="light",
        accent_color="teal",
        layout_density="spacious",
        font_size="small",
        theme_preset="solarized-light",
    )
    with patch("api.users.get_async_redis_client", new=_async_redis(mock_redis)):
        await _store_user_preferences_to_redis("u-rt", saved)
        loaded = await _get_user_preferences_from_redis("u-rt")

    assert loaded.theme == "light"
    assert loaded.accent_color == "teal"
    assert loaded.layout_density == "spacious"
    assert loaded.font_size == "small"
    assert loaded.theme_preset == "solarized-light"


@pytest.mark.asyncio
async def test_update_preferences_raises_redis_error():
    """Redis errors during store propagate as RedisError."""
    mock_redis = AsyncMock()
    mock_redis.set.side_effect = RedisError("timeout")
    with patch("api.users.get_async_redis_client", new=_async_redis(mock_redis)):
        with pytest.raises(RedisError):
            await _store_user_preferences_to_redis("u-xyz", UserPreferences(reasoning_effort="medium"))


# ---------------------------------------------------------------------------
# /chat endpoint: thinking parameters flow through to LLM context
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_send_message_passes_thinking_fields_to_process():
    """The /chat endpoint invokes process_chat_message; verify thinking kwargs reach it."""
    from api.chat import send_message
    from api.schemas_chat import ChatMessage

    msg = ChatMessage(
        content="explain reasoning",
        session_id="sess-001",
        thinking_mode_enabled=True,
        thinking_budget_tokens=8000,
    )

    fake_response_data = MagicMock()
    fake_response_data.model_dump.return_value = {
        "content": "ok",
        "role": "assistant",
        "session_id": "sess-001",
        "message_id": "m-1",
        "timestamp": "2025-01-01T00:00:00Z",
        "metadata": {},
        "thinking_metadata": None,
    }

    mock_request = MagicMock()
    mock_request.state.chat_history_manager = AsyncMock()
    mock_request.state.llm_service = AsyncMock()
    mock_request.state.memory_interface = AsyncMock()
    mock_request.client.host = "127.0.0.1"

    with (
        patch("api.chat.validate_chat_ownership", new=AsyncMock(return_value={})),
        patch("api.chat.process_chat_message", return_value=fake_response_data) as mock_process,
        patch("api.chat.provide_config_manager", return_value=MagicMock(spec=ConfigManager)),
        patch("api.chat.provide_knowledge_base", return_value=MagicMock()),
        patch("api.chat.get_chat_history_manager", return_value=AsyncMock()),
        patch("api.chat.get_llm_service", return_value=AsyncMock()),
        patch("api.chat.get_memory_interface", return_value=AsyncMock()),
        patch("api.chat.log_request_context"),
        patch("api.chat.generate_request_id", return_value="req-001"),
    ):
        await send_message(
            current_user={"user_id": "u-1"},
            message=msg,
            request=mock_request,
            config_manager=MagicMock(spec=ConfigManager),
            knowledge_base=MagicMock(),
        )

    mock_process.assert_awaited_once()
    call_kwargs = mock_process.call_args
    passed_message = call_kwargs[0][0]
    assert passed_message.thinking_mode_enabled is True
    assert passed_message.thinking_budget_tokens == 8000


_SSOT_CHAT_TIMEOUT = 7


def _route_client() -> TestClient:
    """The real chat router with auth and the DI providers overridden; ConfigManager has no chat_timeout."""
    from auth_middleware import get_current_user
    from dependencies import provide_config_manager, provide_knowledge_base

    app = FastAPI()
    app.include_router(chat_router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u-1"}
    app.dependency_overrides[provide_config_manager] = lambda: MagicMock(spec=ConfigManager)
    app.dependency_overrides[provide_knowledge_base] = lambda: MagicMock()
    return TestClient(app)


def test_post_chat_route_reads_timeout_from_ssot_not_config_manager():
    """#23407: POST /api/chat answers 200 and waits with the SSOT chat_timeout, not a ConfigManager field."""
    import asyncio

    from autobot_shared.ssot_config import get_config

    fake_response = MagicMock()
    fake_response.model_dump.return_value = {"content": "ok", "role": "assistant"}
    real_wait_for = asyncio.wait_for
    seen: list = []

    async def _spy_wait_for(awaitable, timeout=None):
        seen.append(timeout)
        return await real_wait_for(awaitable, timeout=timeout)

    with (
        patch.object(get_config().misc, "chat_timeout", _SSOT_CHAT_TIMEOUT),
        patch("api.chat.asyncio.wait_for", new=_spy_wait_for),
        patch("api.chat.validate_chat_ownership", new=AsyncMock(return_value={})),
        patch("api.chat.process_chat_message", new=AsyncMock(return_value=fake_response)),
        patch("api.chat.get_chat_history_manager", return_value=AsyncMock()),
        patch("api.chat.get_llm_service", return_value=AsyncMock()),
        patch("api.chat.get_memory_interface", return_value=AsyncMock()),
    ):
        response = _route_client().post("/api/chat", json={"content": "hi", "session_id": "sess-001"})

    assert response.status_code == 200
    assert float(_SSOT_CHAT_TIMEOUT) in seen


# ---------------------------------------------------------------------------
# Provider params round-trip: effort → provider params
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "effort,provider,expected",
    [
        ("low", "anthropic", {"thinking_tokens": 2000}),
        ("medium", "anthropic", {"thinking_tokens": 5000}),
        ("high", "anthropic", {"thinking_tokens": 10000}),
        ("low", "openai", {"reasoning_effort": "low"}),
        ("high", "openai", {"reasoning_effort": "high"}),
        ("auto", "openai", {}),
        ("medium", "bedrock", {"thinking_tokens": 5000}),
        ("high", "gemini", {}),
        ("low", "vertex", {}),
        ("medium", "unknown-provider", {}),
    ],
)
def test_provider_params_round_trip(effort, provider, expected):
    assert _map_effort_to_provider_params(effort, provider) == expected
