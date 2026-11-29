# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Spacy-free unit tests for the shared cognifier LLM helpers (#21917).

Covers ``response_failed`` / ``is_admission_timeout`` and the batch-failure rule in
``batched_chunk_extract``: only an admission timeout drops a batch; any other error
response keeps the per-chunk fallback.
"""

from __future__ import annotations

import logging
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


def test_response_failed_true_and_warns_on_error(caplog):
    with caplog.at_level(logging.WARNING):
        assert llm_utils.response_failed(_response(error="boom"), what="Unit") is True
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "boom" in warnings[0].getMessage()


@pytest.mark.parametrize("error", [None, ""])
def test_response_failed_false_without_error(error, caplog):
    with caplog.at_level(logging.WARNING):
        assert llm_utils.response_failed(_response(error=error), what="Unit") is False
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


def test_is_admission_timeout_reads_marker():
    assert llm_utils.is_admission_timeout(_response(error="x", metadata={ADMISSION_TIMEOUT_KEY: True})) is True
    assert llm_utils.is_admission_timeout(_response(error="x")) is False
    assert llm_utils.is_admission_timeout(types.SimpleNamespace(error="x", metadata=None)) is False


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
