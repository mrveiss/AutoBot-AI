# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The chat-compare SSE interleaver is bounded and loses no content (#23256)."""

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
