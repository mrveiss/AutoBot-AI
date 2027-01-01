# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A body that arrives in several pieces is read up to the limit, and a longer one says so (#24260)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from autobot_shared.http_body import read_limited
from autobot_shared.testkit.http_responses import streamed_content


def _response(*pieces: bytes, asked: list[bytes] | None = None) -> SimpleNamespace:
    return SimpleNamespace(content=streamed_content(*pieces, asked=asked))


@pytest.mark.asyncio
async def test_every_piece_of_a_body_within_the_limit_is_read() -> None:
    assert await read_limited(_response(b"ab", b"cd", b"ef"), 100) == (b"abcdef", False)


@pytest.mark.asyncio
async def test_a_body_of_exactly_the_limit_is_not_longer() -> None:
    assert await read_limited(_response(b"ab", b"cd"), 4) == (b"abcd", False)


@pytest.mark.asyncio
async def test_a_longer_body_is_cut_at_the_limit_and_no_further_piece_is_asked_for() -> None:
    asked: list[bytes] = []
    assert await read_limited(_response(b"abc", b"def", b"ghi", asked=asked), 4) == (b"abcd", True)
    assert asked == [b"abc", b"def"]


@pytest.mark.asyncio
async def test_an_empty_body_is_empty() -> None:
    assert await read_limited(_response(), 4) == (b"", False)
