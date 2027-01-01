# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A logged or handed-out Ollama endpoint carries no credentials; the dialled one keeps them (#23916)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from chat_workflow import llm_handler

pytestmark = pytest.mark.asyncio

_ENDPOINT = "http://someone:hunter2@gpu.example.test:11500"  # pragma: allowlist secret


async def test_the_discovery_log_and_the_prompt_hook_get_no_credentials(monkeypatch):
    log, hook = MagicMock(), AsyncMock(return_value="prompt")
    monkeypatch.setattr(llm_handler, "logger", log)
    monkeypatch.setattr("chat_workflow.ollama_egress_origins.discover_ollama_url", AsyncMock(return_value=_ENDPOINT))
    monkeypatch.setattr(llm_handler, "_emit_after_prompt_build", AsyncMock(return_value="prompt"))
    monkeypatch.setattr(llm_handler, "_emit_full_prompt_ready", hook)

    dialled = await llm_handler.LLMHandlerMixin()._discover_ollama_from_slm()
    await llm_handler._emit_prompt_hooks("prompt", MagicMock(), "hi", False, _ENDPOINT, "small:model")

    assert dialled == _ENDPOINT  # what is dialled is unchanged
    assert "gpu.example.test:11500" in str(log.info.call_args_list)
    handed_out = str(log.info.call_args_list) + str(hook.call_args_list)
    assert "hunter2" not in handed_out and "someone" not in handed_out
