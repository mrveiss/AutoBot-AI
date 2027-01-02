# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A replaced chunk is dropped under its entry's claim; an id that holds nothing needs none (#24336)."""

from __future__ import annotations

import pytest

from autobot_shared.coordination import work_claims
from knowledge.document_ingest import drop_replaced_by_duplicate
from tests.helpers._storing_kb import StoringFakeKB

_STORED_ELSEWHERE = {"status": "duplicate", "fact_id": "elsewhere"}


@pytest.fixture
def kb(monkeypatch):
    async def _no_client(database: str = "main"):
        return None

    monkeypatch.setattr(work_claims, "get_async_redis_client", _no_client)
    with StoringFakeKB().rows_patched() as held:
        yield held


async def test_an_id_that_holds_nothing_has_no_chunk_to_drop(kb) -> None:
    await drop_replaced_by_duplicate(kb, "new", dict(_STORED_ELSEWHERE))

    assert kb.rows == {}


async def test_a_chunk_that_cannot_be_claimed_stays_and_the_write_says_so(kb) -> None:
    await kb.store_fact("old words", {}, "doc")

    with pytest.raises(RuntimeError, match="could not drop replaced chunk doc"):
        await drop_replaced_by_duplicate(kb, "doc", dict(_STORED_ELSEWHERE))

    assert kb.rows["doc"]["content"] == "old words"
