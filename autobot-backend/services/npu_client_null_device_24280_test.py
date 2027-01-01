# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A worker that does not know its device answers null, and the backend's client takes that (#24280)."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

from services import npu_client


def _client(monkeypatch, answer: dict) -> npu_client.NPUClient:
    @asynccontextmanager
    async def _request(*_args, **_kwargs):
        yield MagicMock(status=200, json=AsyncMock(return_value=answer))

    client = npu_client.NPUClient("http://worker")
    client._get_session = AsyncMock(return_value=MagicMock(get=_request, post=_request))
    monkeypatch.setattr(npu_client, "assert_egress_policy", AsyncMock())
    return client


async def test_device_info_with_a_null_device_and_no_manager(monkeypatch):
    client = _client(monkeypatch, {"selected_device": None, "model_manager": None})

    info = await client.get_device_info()

    assert info is not None
    assert (info.selected_device, info.device_name) == ("UNKNOWN", "")
    assert (info.is_npu, info.is_gpu, info.is_cpu) == (False, False, False)


async def test_an_embedding_answer_with_a_null_device(monkeypatch):
    client = _client(monkeypatch, {"embeddings": [[1.0]], "mock": False, "device": None})

    result = await client.generate_embeddings(["text"], "nomic-embed-text")

    assert result.device == "UNKNOWN"
