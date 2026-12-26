# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#23906: a shutdown that cancels an upload during its insert removes the file only when no row names it."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from transcriber import upload_store


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("named", "kept"),
    [
        (AsyncMock(return_value=True), True),
        (AsyncMock(return_value=False), False),
        (AsyncMock(side_effect=RuntimeError("database closed")), True),
    ],
    ids=["row committed", "no row", "cannot be told"],
)
async def test_a_cancelled_insert_keeps_the_file_unless_surely_unnamed(tmp_path, named, kept):
    part, dest = tmp_path / ".a.part", tmp_path / "a.wav"
    await asyncio.to_thread(part.write_bytes, b"audio")
    reached = asyncio.Event()

    async def insert(_path):
        reached.set()
        await asyncio.Event().wait()

    start = AsyncMock()
    keeping = asyncio.ensure_future(upload_store._keep(part, dest, insert, start, named))
    await asyncio.wait_for(reached.wait(), 5)
    keeping.cancel()
    with pytest.raises(asyncio.CancelledError):
        await keeping

    assert dest.exists() is kept and not part.exists()
    named.assert_awaited_once_with(str(dest))
    start.assert_not_awaited()
