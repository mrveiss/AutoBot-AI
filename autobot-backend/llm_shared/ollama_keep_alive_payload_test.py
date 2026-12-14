# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``keep_alive`` rides the chat request payloads when set and is omitted when unset (#22809)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from autobot_shared import chat_model_context as ctx
from autobot_shared import ssot_config
from llm_shared.models import LLMRequest
from llm_shared.providers.ollama import _apply_chat_fields

_KEEP_ALIVE = "30m"


def _load_real_helpers():
    """The real ``ollama_helpers``: the backend conftest registers a MagicMock stub for ``llm_shared``, so the
    package attribute is not the module. Loaded from its file, bound to no ``sys.modules`` entry."""
    path = Path(__file__).with_name("ollama_helpers.py")
    spec = importlib.util.spec_from_file_location("ollama_helpers_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ollama_helpers = _load_real_helpers()


@pytest.fixture(autouse=True)
def _chat_model(monkeypatch):
    monkeypatch.setattr(ctx, "is_chat_model", lambda model: True)
    monkeypatch.setattr(ollama_helpers, "chat_context_options", lambda model: {})


def _set_keep_alive(monkeypatch, value) -> None:
    """The SSOT field is the one source ``chat_keep_alive_field`` reads (#22809)."""
    monkeypatch.setattr(ssot_config.config.llm, "llm_keep_alive", value)


def _chat_fields() -> dict:
    data = {"options": {}}
    request = LLMRequest(messages=[{"role": "user", "content": "hi"}], model_name="m")
    _apply_chat_fields(data, request, "m")
    return data


def test_apply_chat_fields_sends_keep_alive_when_set(monkeypatch):
    _set_keep_alive(monkeypatch, _KEEP_ALIVE)
    assert _chat_fields()["keep_alive"] == _KEEP_ALIVE


def test_apply_chat_fields_omits_keep_alive_when_unset(monkeypatch):
    _set_keep_alive(monkeypatch, None)
    assert "keep_alive" not in _chat_fields()


class _FakeClient:
    posted: dict = {}

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, json):
        type(self).posted = json
        response = MagicMock()
        response.json.return_value = {"response": "ok"}
        return response


async def _generate_payload(monkeypatch) -> dict:
    monkeypatch.setattr(ollama_helpers.httpx, "AsyncClient", _FakeClient)
    await ollama_helpers.call_ollama_generate("p", "m", "http://ollama.invalid")
    return _FakeClient.posted


@pytest.mark.asyncio
async def test_generate_payload_has_keep_alive_when_set(monkeypatch):
    _set_keep_alive(monkeypatch, _KEEP_ALIVE)
    assert (await _generate_payload(monkeypatch))["keep_alive"] == _KEEP_ALIVE


@pytest.mark.asyncio
async def test_generate_payload_omits_keep_alive_when_unset(monkeypatch):
    _set_keep_alive(monkeypatch, None)
    assert "keep_alive" not in await _generate_payload(monkeypatch)
