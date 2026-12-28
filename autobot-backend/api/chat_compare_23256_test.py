# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The chat-compare SSE interleaver is bounded and loses no content (#23256)."""

import asyncio
from unittest.mock import patch

import pytest

from api import chat_compare


@pytest.mark.asyncio
async def test_every_chunk_is_delivered_through_a_queue_smaller_than_the_stream():
    async def fake_stream(spec, _messages, _user_id=None):
        for n in range(20):
            yield f"{spec}-{n}"

    with (
        patch.object(chat_compare, "COMPARE_QUEUE_MAX", 2),
        patch.object(chat_compare, "_stream_single_model", fake_stream),
    ):
        items = [item async for item in chat_compare._fan_out_stream(["a", "b"], [])]

    assert sorted(items) == sorted(f"{spec}-{n}" for spec in "ab" for n in range(20))


@pytest.mark.asyncio
async def test_a_raising_generator_still_lets_the_reader_finish():
    async def fake_stream(spec, _messages, _user_id=None):
        yield f"{spec}-0"
        if spec == "bad":
            raise RuntimeError("boom")
        yield f"{spec}-1"

    with patch.object(chat_compare, "_stream_single_model", fake_stream):
        items = await asyncio.wait_for(_collect(["good", "bad"]), 2.0)

    assert "good-1" in items and "bad-0" in items


async def _collect(specs):
    return [item async for item in chat_compare._fan_out_stream(specs, [])]


@pytest.mark.asyncio
async def test_closing_the_reader_early_cancels_the_producer_tasks():
    cancelled = asyncio.Event()

    async def endless(_spec, _messages, _user_id=None):
        try:
            while True:
                yield "x"
                await asyncio.sleep(0)
        finally:
            cancelled.set()

    with (
        patch.object(chat_compare, "COMPARE_QUEUE_MAX", 1),
        patch.object(chat_compare, "_stream_single_model", endless),
    ):
        gen = chat_compare._fan_out_stream(["a"], [])
        await gen.__anext__()
        await gen.aclose()
        await asyncio.wait_for(cancelled.wait(), 1.0)
