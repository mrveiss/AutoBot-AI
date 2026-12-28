# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Spacy-free unit tests for the shared cognifier LLM helpers (#21917).

Covers the batch-failure rule in
``batched_chunk_extract``: only an admission timeout drops a batch; any other error
response keeps the per-chunk fallback.
"""

from __future__ import annotations

import types
from unittest.mock import AsyncMock

import pytest

from knowledge.pipeline.cognifiers import llm_utils
from llm_shared.admission import ADMISSION_TIMEOUT_KEY

_CHUNKS = [types.SimpleNamespace(content="a"), types.SimpleNamespace(content="b")]


def _response(error=None, metadata=None, content=""):
    return types.SimpleNamespace(error=error, metadata=metadata or {}, content=content)


def _batch_call(llm, extract_one, chunks):
    return llm_utils.batched_chunk_extract(
        chunks,
        llm=llm,
        batch_prompt_template="{chunks}",
        llm_type="extraction",
        max_chunk_chars=0,
        convert=lambda raw, chunk: [],
        extract_one=extract_one,
        batching_enabled=True,
    )


@pytest.mark.asyncio
async def test_admission_timeout_drops_batch_without_per_chunk_calls():
    llm = types.SimpleNamespace(
        chat=AsyncMock(return_value=_response(error="queue", metadata={ADMISSION_TIMEOUT_KEY: True}))
    )
    extract_one = AsyncMock(return_value=["x"])
    assert await _batch_call(llm, extract_one, _CHUNKS) == []
    extract_one.assert_not_called()


@pytest.mark.asyncio
async def test_other_error_falls_back_per_chunk():
    llm = types.SimpleNamespace(chat=AsyncMock(return_value=_response(error="provider unavailable")))
    extract_one = AsyncMock(return_value=["x"])
    assert await _batch_call(llm, extract_one, _CHUNKS) == ["x", "x"]
    assert extract_one.await_count == 2
