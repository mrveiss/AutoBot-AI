# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Chat's readers of the Ollama address: the shipped ``config.yaml`` loopback counts as unset (#18357)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import chat_workflow
from autobot_shared.ssot_config import config as ssot_config
from chat_workflow import delegation, llm_handler, ollama_egress_origins
from chat_workflow.llm_handler import LLMHandlerMixin

_SHIPPED = "http://127.0.0.1:11434"
_SSOT = "http://ssot.example.test:11434"


@pytest.fixture(autouse=True)
def _ssot(monkeypatch):
    monkeypatch.setattr(ssot_config.llm, "ollama_endpoint", _SSOT)


def _manager(endpoint: object) -> SimpleNamespace:
    return SimpleNamespace(
        get_nested=lambda path, default=None: endpoint,
        get_nested_loaded=lambda path, default=None: {"endpoint": endpoint},
    )


@pytest.mark.parametrize(
    ("typed", "dialled"),
    [
        pytest.param(_SHIPPED, _SSOT, id="shipped-default"),
        pytest.param("http://localhost:11434", _SSOT, id="shipped-localhost"),
        pytest.param(None, _SSOT, id="unset"),
        pytest.param("http://typed.example.test:11500", "http://typed.example.test:11500", id="typed"),
        pytest.param("typed.example.test:11500", "http://typed.example.test:11500", id="no-scheme"),
    ],
)
def test_the_chat_turn_s_configured_endpoint(monkeypatch, typed, dialled):
    monkeypatch.setattr(llm_handler, "provide_config_manager", lambda: _manager(typed))

    assert LLMHandlerMixin()._get_ollama_endpoint() == f"{dialled}/api/generate"


def test_an_unreadable_config_dials_the_ssot(monkeypatch):
    def broken():
        raise RuntimeError("config down")

    monkeypatch.setattr(llm_handler, "provide_config_manager", broken)

    assert LLMHandlerMixin()._get_ollama_endpoint() == f"{_SSOT}/api/generate"


def test_an_endpoint_without_a_scheme_is_admitted_as_it_is_dialled(monkeypatch):
    monkeypatch.setattr(ollama_egress_origins, "provide_config_manager", lambda: _manager("10.0.0.6:11500"))

    assert "http://10.0.0.6:11500" in ollama_egress_origins._config_origins()


def test_credentials_in_an_endpoint_add_no_trusted_origin(monkeypatch):
    spoofed = "http://10.0.0.6:11434@evil.example.test:80/"
    monkeypatch.setattr(ollama_egress_origins, "provide_config_manager", lambda: _manager(spoofed))

    assert "http://evil.example.test:80" not in ollama_egress_origins._config_origins()


def test_a_subagent_posts_where_the_chat_turn_would(monkeypatch):
    seen: list = []

    async def loop(ctx):
        seen.append(ctx.ollama_endpoint)
        yield (["done"], [], None)

    asked: list = []
    manager = SimpleNamespace(get_ollama_endpoint_for_model=lambda model: asked.append(model) or _SSOT)
    monkeypatch.setattr("dependencies.provide_config_manager", lambda: manager)

    with patch.object(
        chat_workflow,
        "get_chat_workflow_manager",
        return_value=SimpleNamespace(_execute_llm_continuation_loop=loop),
    ):
        answer = asyncio.run(delegation._run_internal_subagent("task", "research_agent", 0))

    assert (answer, seen) == ("done", [f"{_SSOT}/api/generate"])
    assert asked == [ssot_config.llm.default_model]
