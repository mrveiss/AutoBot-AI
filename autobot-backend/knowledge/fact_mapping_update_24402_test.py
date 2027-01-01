# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24402 on the update path: a mapping another fact took over survives the update of the one that had it."""

from __future__ import annotations

from unittest.mock import AsyncMock

import fakeredis
import pytest

from autobot_shared.content_digest import fact_dedup_key
from knowledge.fact_content_hash import FactContentHashMixin
from knowledge.fact_projection import FactProjectionMixin

_OLD_TEXT = "content_hash:%s" % fact_dedup_key("old")
_OLD_KEY = "unique_key:man_page:k"
_HELD_BY = pytest.mark.parametrize("held_by", ["f2", "f1"], ids=["taken-over", "contrast-own"])


class _KB(FactProjectionMixin, FactContentHashMixin):
    def __init__(self, held_by: str) -> None:
        self.redis_client = fakeredis.FakeRedis()
        self.redis_client.set(_OLD_TEXT, held_by)
        self.redis_client.set(_OLD_KEY, held_by)
        self._delete_fact_from_vector_store = AsyncMock()


def _left(held_by: str) -> bytes | None:
    return b"f2" if held_by == "f2" else None


@_HELD_BY
async def test_replacing_a_fact_drops_only_its_own_mappings(held_by) -> None:
    kb = _KB(held_by)

    await kb._withdraw_replaced("f1", ({"content": "old"}, {"unique_key": "k"}), {"unique_key": "new"})

    assert [kb.redis_client.get(key) for key in (_OLD_TEXT, _OLD_KEY)] == [_left(held_by)] * 2


@_HELD_BY
async def test_a_content_update_drops_only_its_own_text_mapping(held_by) -> None:
    kb = _KB(held_by)

    await kb._refresh_content_hash("f1", "old", "new")

    assert kb.redis_client.get(_OLD_TEXT) == _left(held_by)
    assert kb.redis_client.get("content_hash:%s" % fact_dedup_key("new")) == b"f1"
