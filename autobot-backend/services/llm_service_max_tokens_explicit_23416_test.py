# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23416: ``LLMService`` marks a caller's own ``max_tokens`` before the task default fills it.

The Ollama builder sends ``num_predict`` only for that marked cap, so the marker must come from the caller's
argument, never from the filled-in default. ``LLMRequest`` is replaced by a recorder that stops the call.
The harness stubs ``services.llm_service``, so the genuine module is loaded and patched directly.
"""

from unittest.mock import MagicMock, patch

import pytest

from testkit.real_llm_service import load_real_llm_service

_llm_service_mod = load_real_llm_service()
LLMService = _llm_service_mod.LLMService


class _Stop(Exception):
    """Raised by the recorder once the request is built."""


def _recorder(seen: list):
    def _build(**kwargs):
        seen.append(kwargs)
        raise _Stop

    return _build


async def _built_via_chat(max_tokens) -> dict:
    seen: list = []
    with patch.object(_llm_service_mod, "LLMRequest", side_effect=_recorder(seen)), pytest.raises(_Stop):
        await LLMService(registry=MagicMock()).chat([{"role": "user", "content": "hi"}], max_tokens=max_tokens)
    return seen[0]


async def _built_via_stream(max_tokens) -> dict:
    seen: list = []
    with patch.object(_llm_service_mod, "LLMRequest", side_effect=_recorder(seen)), pytest.raises(_Stop):
        stream = LLMService(registry=MagicMock()).stream([{"role": "user", "content": "hi"}], max_tokens=max_tokens)
        async for _ in stream:
            pass
    return seen[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("build", [_built_via_chat, _built_via_stream], ids=["chat", "stream"])
async def test_a_task_default_max_tokens_is_not_marked_explicit(build):
    built = await build(None)
    assert built["max_tokens"] is not None and built["max_tokens_explicit"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("build", [_built_via_chat, _built_via_stream], ids=["chat", "stream"])
async def test_a_callers_own_max_tokens_is_marked_explicit(build):
    built = await build(300)
    assert built["max_tokens"] == 300 and built["max_tokens_explicit"] is True
